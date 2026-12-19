"""python -m ops_report.web: sobe a API em 127.0.0.1 pelo waitress.

O servidor de desenvolvimento do Werkzeug segura uma thread por conexão
sem prazo; o waitress fecha conexão parada, limita quantas ficam abertas e
recusa cabeçalho e corpo grandes antes de chegar ao Flask.
"""

import argparse
import dataclasses
import logging
import sys
from pathlib import Path

import waitress
from flask import Flask, Response, request

from ops_report.arquivos import ArquivoRecusado
from ops_report.config import BANCO_PADRAO, CAMINHO_ENV, ConfigInvalida, carregar_api
from ops_report.web.app import create_app
from ops_report.web.db import BancoInvalido
from ops_report.web.envio import MAX_CORPO_ENVIO

logger = logging.getLogger("ops_report.web.servidor")

AJUSTES = {
    "threads": 4,
    # Conexão sem tráfego por 30 s é fechada: conexões lentas de propósito
    # não seguram as threads.
    "channel_timeout": 30,
    "connection_limit": 20,
    "max_request_header_size": 16 * 1024,
    # O maior corpo aceito, o do envio de CSV; a API corta o dela em MAX_CORPO.
    "max_request_body_size": MAX_CORPO_ENVIO,
    # Cabeçalho Server sem nome nem versão do servidor.
    "ident": "ops-report",
    "expose_tracebacks": False,
    "clear_untrusted_proxy_headers": True,
}


def registrar_pedidos(app: Flask) -> Flask:
    """Log de cada pedido só com método, caminho e código, nunca a query.

    A query pode carregar um token colado na URL por engano.
    """

    @app.after_request
    def _registrar(resposta: Response) -> Response:
        logger.info("%r %r %s", request.method, request.path, resposta.status_code)
        return resposta

    return app


def main(env: Path = CAMINHO_ENV, argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ops_report.web")
    parser.add_argument(
        "--banco", type=Path, default=BANCO_PADRAO, help="arquivo do histórico"
    )
    args = parser.parse_args([] if argv is None else argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        config = carregar_api(env)
    except ConfigInvalida as erro:
        print(f"configuração inválida: {erro}", file=sys.stderr)
        return 1
    config = dataclasses.replace(config, banco=args.banco)
    try:
        app = create_app(config)
    except ArquivoRecusado as erro:
        print(f"banco recusado: {erro.motivo}", file=sys.stderr)
        return 1
    except BancoInvalido:
        print("banco recusado: schema mais novo que o código", file=sys.stderr)
        return 1
    waitress.serve(
        registrar_pedidos(app), host="127.0.0.1", port=config.porta, **AJUSTES
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv[1:]))

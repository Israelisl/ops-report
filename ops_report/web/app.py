"""API do histórico: create_app(config) monta o Flask com o banco já preparado.

Toda resposta, de sucesso ou de erro, sai em JSON com cabeçalhos de
segurança; erro devolve só a mensagem genérica do código, sem stack trace,
caminho nem versão.
"""

import logging

from flask import Flask, Response, jsonify
from werkzeug.exceptions import HTTPException

from ops_report.config import ConfigAPI
from ops_report.web import db

logger = logging.getLogger(__name__)

MAX_CORPO = 1024 * 1024
MENSAGENS = {
    400: "requisição inválida",
    401: "não autorizado",
    404: "não encontrado",
    405: "método não permitido",
    409: "relatório já registrado",
    413: "corpo grande demais",
    415: "use Content-Type: application/json",
    429: "limite de requisições excedido",
    500: "erro interno",
}
CABECALHOS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'",
}


def _erro(codigo: int) -> tuple[Response, int]:
    resposta = jsonify(erro=MENSAGENS.get(codigo, MENSAGENS[500]))
    if codigo == 401:
        resposta.headers["WWW-Authenticate"] = "Bearer"
    return resposta, codigo


def create_app(config: ConfigAPI) -> Flask:
    db.preparar_banco(config.banco)
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=MAX_CORPO, DEBUG=False)

    @app.after_request
    def _cabecalhos(resposta: Response) -> Response:
        resposta.headers.update(CABECALHOS)
        return resposta

    @app.errorhandler(HTTPException)
    def _erro_http(erro: HTTPException):
        resposta, codigo = _erro(erro.code if erro.code in MENSAGENS else 500)
        if codigo == 405 and erro.get_headers():
            permitidos = dict(erro.get_headers()).get("Allow")
            if permitidos:
                resposta.headers["Allow"] = permitidos
        return resposta, codigo

    @app.errorhandler(Exception)
    def _erro_interno(erro: Exception):
        logger.warning("erro interno: %s", type(erro).__name__)
        return _erro(500)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app

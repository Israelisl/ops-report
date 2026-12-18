"""Painel do histórico: HTML somente leitura sobre o banco da API.

Protegido por HTTP Basic (usuário fixo, senha do .env). Todo texto do banco
veio do CSV e é dado não confiável: sai só pelo autoescape do Jinja.
"""

import base64
import binascii
import hmac
import logging

from flask import Blueprint, Response, render_template, request

from ops_report.config import ConfigAPI

logger = logging.getLogger(__name__)

USUARIO = "operador"
MAX_CABECALHO_BASIC = 1024
DESAFIO = 'Basic realm="ops-report painel", charset="UTF-8"'
MENSAGENS = {
    401: "Acesso não autorizado",
    404: "Página não encontrada",
    405: "Método não permitido",
    429: "Muitas tentativas. Aguarde um minuto e tente de novo.",
    500: "Erro interno",
}


def ler_basic(cabecalho: str | None) -> tuple[bytes, bytes] | None:
    """Usuário e senha do "Authorization: Basic ..."; None se fora do formato.

    Lido aqui e não por request.authorization: o Werkzeug levanta ValueError
    com caractere fora do ASCII no cabeçalho, o que viraria 500.
    """
    if not cabecalho or len(cabecalho) > MAX_CABECALHO_BASIC:
        return None
    esquema, _, codificado = cabecalho.partition(" ")
    codificado = codificado.strip()
    if esquema.lower() != "basic" or not codificado.isascii():
        return None
    try:
        par = base64.b64decode(codificado, validate=True)
    except (binascii.Error, ValueError):
        return None
    usuario, separador, senha = par.partition(b":")
    if not separador:
        return None
    return usuario, senha


def credenciais_validas(cabecalho: str | None, senha: str) -> bool:
    """Usuário e senha comparados em bytes, sem parar no primeiro que falha.

    Em bytes porque compare_digest com str recusa texto fora do ASCII, e uma
    senha com acento viraria 500 em vez de 401.
    """
    par = ler_basic(cabecalho)
    if par is None:
        return False
    usuario_ok = hmac.compare_digest(par[0], USUARIO.encode("utf-8"))
    senha_ok = hmac.compare_digest(par[1], senha.encode("utf-8"))
    return usuario_ok & senha_ok


def pagina_de_erro(codigo: int) -> tuple[Response, int]:
    """Página genérica: só a mensagem fixa do código, sem detalhe do erro."""
    codigo = codigo if codigo in MENSAGENS else 500
    resposta = Response(
        render_template("erro.html", codigo=codigo, mensagem=MENSAGENS[codigo]),
        mimetype="text/html",
    )
    if codigo == 401:
        resposta.headers["WWW-Authenticate"] = DESAFIO
    return resposta, codigo


def criar_painel(config: ConfigAPI) -> Blueprint:
    painel = Blueprint(
        "painel",
        __name__,
        url_prefix="/painel",
        template_folder="templates",
        static_folder="static",
    )

    @painel.before_request
    def _exigir_senha():
        cabecalho = request.headers.get("Authorization")
        if not credenciais_validas(cabecalho, config.senha_painel):
            logger.warning("painel: autenticação recusada de %r", request.remote_addr)
            return pagina_de_erro(401)
        return None

    @painel.get("/")
    def lista():
        return render_template("lista.html")

    return painel

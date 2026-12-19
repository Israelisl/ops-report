"""API do histórico: create_app(config) monta o Flask com o banco já preparado.

Toda resposta, de sucesso ou de erro, sai em JSON com cabeçalhos de
segurança; erro devolve só a mensagem genérica do código, sem stack trace,
caminho nem versão.
"""

import hmac
import json
import logging
import os
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from flask import Blueprint, Flask, Response, abort, g, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.exceptions import HTTPException

from ops_report import dono
from ops_report.config import ConfigAPI
from ops_report.models import FORMATO_HORARIO_UTC
from ops_report.web import db
from ops_report.web.envio import registrar_envio
from ops_report.web.painel import conta_no_limite_de_401, criar_painel, pagina_de_erro
from ops_report.web.relatorio import RelatorioInvalido, validar_relatorio

logger = logging.getLogger(__name__)

MAX_CORPO = 1024 * 1024
MENSAGENS = {
    400: "requisição inválida",
    401: "não autorizado",
    403: "conexão de outro usuário da máquina",
    404: "não encontrado",
    405: "método não permitido",
    409: "relatório já registrado",
    413: "corpo grande demais",
    415: "use Content-Type: application/json",
    429: "limite de requisições excedido",
    500: "erro interno",
    503: "serviço ocupado",
}
LIMITE_PADRAO = 20
MAX_PAGINA = 100_000
NUMERO = re.compile(r"[0-9]{1,6}")
PORTA = re.compile(r"[0-9]{1,5}")
CABECALHOS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
# Painel: CSS, fontes, imagens e scripts só em arquivo do próprio servidor. Sem
# 'unsafe-inline', um HTML injetado não executa nem estiliza. A API segue com
# default-src 'none', que também proíbe script.
CSP_PAINEL = (
    "default-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
    "script-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
# A página do formulário de envio muda dois cabeçalhos e nada mais. Com
# no-referrer o navegador manda "Origin: null" no próprio formulário, e o
# envio exige o Origin; same-origin segue sem contar nada a outro site.
CABECALHOS_DO_ENVIO = {
    "Content-Security-Policy": CSP_PAINEL.replace(
        "form-action 'none'", "form-action 'self'"
    ),
    "Referrer-Policy": "same-origin",
}


def _erro(codigo: int) -> tuple[Response, int]:
    resposta = jsonify(erro=MENSAGENS.get(codigo, MENSAGENS[500]))
    if codigo == 401:
        resposta.headers["WWW-Authenticate"] = "Bearer"
    return resposta, codigo


def autorizado(cabecalho: str | None, token: str) -> bool:
    """Só "Authorization: Bearer <token>"; nada de query string ou outro cabeçalho.

    A comparação é em bytes: com str, compare_digest levanta TypeError para
    texto fora do ASCII (um acento no cabeçalho viraria 500). O errors="replace"
    troca o que não codifica por "?", que não existe no alfabeto do token.
    """
    if not cabecalho:
        return False
    esquema, _, recebido = cabecalho.partition(" ")
    if esquema.lower() != "bearer":
        return False
    return hmac.compare_digest(
        recebido.encode("utf-8", "replace"), token.encode("utf-8", "replace")
    )


def _porta_do_environ(chave: str) -> int | None:
    """Porta do environ: texto no waitress, int no servidor do Werkzeug."""
    valor = request.environ.get(chave)
    if type(valor) is int:
        valor = str(valor)
    if not isinstance(valor, str) or not PORTA.fullmatch(valor):
        return None
    return int(valor)


def do_usuario_do_programa() -> bool:
    """A conexão vem de um socket do mesmo usuário que roda a API.

    Sem porta legível ou sem dono único na tabela do kernel, a resposta é
    não: na dúvida, ninguém de fora passa.
    """
    porta_cliente = _porta_do_environ("REMOTE_PORT")
    porta_servidor = _porta_do_environ("SERVER_PORT")
    if porta_cliente is None or porta_servidor is None:
        return False
    return dono.uid_da_conexao(porta_cliente, porta_servidor) == os.getuid()


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    objeto = dict(pares)
    if len(objeto) != len(pares):
        raise ValueError("chave repetida no JSON")
    return objeto


def _recusar_constante(_nome: str) -> float:
    raise ValueError("NaN e Infinity não são JSON")


def _ler_json() -> object:
    """Content-Type obrigatório (415), corpo até MAX_CORPO (413), JSON estrito (400).

    Recursão funda ("[[[[...") e número gigante também viram 400, nunca 500.
    """
    if request.mimetype != "application/json":
        abort(415)
    corpo = request.get_data(cache=False)
    try:
        return json.loads(
            corpo,
            object_pairs_hook=_sem_chave_repetida,
            parse_constant=_recusar_constante,
        )
    except (ValueError, RecursionError):
        abort(400)


def _numero(nome: str, padrao: int, maximo: int) -> int:
    valor = request.args.get(nome)
    if valor is None:
        return padrao
    if not NUMERO.fullmatch(valor) or not 1 <= int(valor) <= maximo:
        abort(400)
    return int(valor)


def _rotas_v1(config: ConfigAPI) -> Blueprint:
    v1 = Blueprint("v1", __name__, url_prefix="/v1")

    def conexao(abrir: Callable[[Path], sqlite3.Connection]) -> sqlite3.Connection:
        """Uma por requisição; teardown fecha. A rota escolhe leitura ou gravação."""
        g.conexao = abrir(config.banco)
        return g.conexao

    @v1.before_request
    def _exigir_token():
        if not autorizado(request.headers.get("Authorization"), config.token):
            logger.warning("autenticação recusada de %r", request.remote_addr)
            abort(401)

    @v1.teardown_app_request
    def _fechar_conexao(_erro):
        conexao_aberta = g.pop("conexao", None)
        if conexao_aberta is not None:
            conexao_aberta.close()

    @v1.post("/reports")
    def receber_relatorio():
        try:
            relatorio = validar_relatorio(_ler_json())
        except RelatorioInvalido as erro:
            logger.info("relatório recusado: %s", erro.motivo)
            abort(400)
        recebido_em = f"{datetime.now(UTC):{FORMATO_HORARIO_UTC}}"
        try:
            db.gravar_relatorio(conexao(db.conectar_gravacao), relatorio, recebido_em)
        except db.RunIdRepetido:
            abort(409)
        logger.info("relatório gravado: run_id=%s", relatorio["run_id"])
        return {"run_id": relatorio["run_id"]}, 201

    @v1.get("/reports")
    def listar_relatorios():
        limite = _numero("limite", LIMITE_PADRAO, db.MAX_LIMITE)
        pagina = _numero("pagina", 1, MAX_PAGINA)
        execucoes = db.listar_execucoes(
            conexao(db.conectar_leitura), limite, (pagina - 1) * limite
        )
        return {
            "execucoes": execucoes,
            "pagina": pagina,
            "limite": limite,
            # Página cheia sugere que há mais; a seguinte pode vir vazia.
            "proxima": pagina + 1 if len(execucoes) == limite else None,
        }

    return v1


def create_app(config: ConfigAPI) -> Flask:
    db.preparar_banco(config.banco)
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=MAX_CORPO, DEBUG=False)

    # Só o Host local com a porta da API: um site que aponte o próprio domínio
    # para 127.0.0.1 (DNS rebinding) chega aqui com o Host dele e recebe 400.
    hosts = {f"127.0.0.1:{config.porta}", f"localhost:{config.porta}"}

    @app.before_request
    def _conferir_host():
        if request.host.lower() not in hosts:
            abort(400)

    # Registrado antes do Limiter: a conexão de outro usuário da máquina
    # recebe 403 sem gastar o limite do IP, que é o mesmo 127.0.0.1 do
    # operador, e sem chegar ao token nem à senha.
    @app.before_request
    def _conferir_dono():
        if not do_usuario_do_programa():
            logger.warning("conexão recusada: não é do usuário do programa")
            abort(403)

    @app.after_request
    def _cabecalhos(resposta: Response) -> Response:
        resposta.headers.update(CABECALHOS)
        if _no_painel():
            resposta.headers["Content-Security-Policy"] = CSP_PAINEL
        if g.get("formulario_de_envio", False):
            resposta.headers.update(CABECALHOS_DO_ENVIO)
        return resposta

    painel_ligado = config.senha_painel is not None

    def _no_painel() -> bool:
        return painel_ligado and (
            request.path == "/painel" or request.path.startswith("/painel/")
        )

    def _resposta_de_erro(codigo: int) -> tuple[Response, int]:
        """No painel, página HTML genérica; no resto, o JSON da API."""
        return pagina_de_erro(codigo) if _no_painel() else _erro(codigo)

    @app.errorhandler(HTTPException)
    def _erro_http(erro: HTTPException):
        codigo = erro.code if erro.code in MENSAGENS else 500
        resposta, codigo = _resposta_de_erro(codigo)
        if codigo == 405 and erro.get_headers():
            permitidos = dict(erro.get_headers()).get("Allow")
            if permitidos:
                resposta.headers["Allow"] = permitidos
        return resposta, codigo

    @app.errorhandler(Exception)
    def _erro_interno(erro: Exception):
        logger.warning("erro interno: %s", type(erro).__name__)
        return _resposta_de_erro(500)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # Limite por IP, guardado na memória do processo. O limite de 401 só conta
    # respostas 401, mas quando estoura vale para todo pedido daquele IP.
    limiter = Limiter(
        get_remote_address,
        app=app,
        default_limits=[config.limite_geral],
        storage_uri="memory://",
        headers_enabled=False,
    )
    v1 = _rotas_v1(config)
    limiter.limit(
        config.limite_401,
        deduct_when=lambda resposta: resposta.status_code == 401,
        override_defaults=False,
    )(v1)
    app.register_blueprint(v1)
    if config.senha_painel is not None:
        painel = criar_painel(config, limiter)
        registrar_envio(painel, config, limiter)
        limiter.limit(
            config.limite_401_painel,
            deduct_when=conta_no_limite_de_401,
            override_defaults=False,
        )(painel)
        app.register_blueprint(painel)
    return app

"""Envio de um CSV pelo painel: a única rota do navegador que grava.

O corpo é dado não confiável. O formulário é lido na memória, com teto de
bytes, de partes e de tamanho de cada campo, e nenhum arquivo temporário.
"""

import codecs
import contextlib
import hashlib
import hmac
import io
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

import limits
from flask import Blueprint, Response, g, redirect, render_template, request, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.formparser import MultiPartParser
from werkzeug.http import parse_options_header
from werkzeug.wsgi import get_content_length, get_input_stream

from ops_report.api_client import montar_relatorio
from ops_report.config import BANCO_DEMO, ConfigAPI
from ops_report.models import (
    ARQUIVO_CSV,
    FORMATO_HORARIO_UTC,
    RUN_ID,
    Contagens,
    ResumoExecucao,
    novo_run_id,
    status_da_execucao,
)
from ops_report.validation import (
    COLUNAS,
    MAX_REGISTROS,
    ArquivoInvalido,
    validar_conteudo,
)
from ops_report.web import db
from ops_report.web.relatorio import validar_relatorio

logger = logging.getLogger(__name__)

MAX_CSV = 1024 * 1024
# O corpo traz o CSV dentro de um envelope multipart (separadores, cabeçalhos
# das partes e token): a folga deixa passar um CSV de exatamente MAX_CSV.
MAX_CORPO_ENVIO = MAX_CSV + 64 * 1024
# Nomes dos campos do formulário: um de texto e um de arquivo; nada mais.
CAMPOS_DE_TEXTO = ["token"]
CAMPOS_DE_ARQUIVO = ["arquivo"]
MAX_PARTES = 2
# Teto do campo de texto e do cabeçalho de cada parte. O Werkzeug aplica o
# mesmo teto ao que tem em mãos, então o bloco de leitura precisa ser menor.
MAX_CAMPO_FORMULARIO = 16 * 1024
BLOCO_LEITURA = 8 * 1024

# O token vale só para esta ação e por este tempo; dentro dele, pode ser reusado.
ACAO = "enviar-csv"
VALIDADE_TOKEN = 30 * 60
FORMATO_TOKEN = re.compile(r"([0-9]{1,12})\.([0-9a-f]{64})")

GRANDE_DEMAIS = "O arquivo passa de 1 MiB, ou o formulário tem partes demais."
FORMULARIO_INVALIDO = "Formulário inválido. Escolha um único arquivo CSV."
NOME_INVALIDO = (
    "Nome de arquivo não aceito. Use até 60 letras sem acento, números, hífen ou "
    "sublinhado, com final .csv."
)
PEDIDO_RECUSADO = (
    "Envio recusado: o formulário expirou ou não é deste painel. "
    "Abra Enviar CSV e tente de novo."
)
CONTEUDO_REPETIDO = "Este arquivo já foi enviado, e nada foi gravado de novo."
HISTORICO_CHEIO = (
    f"O histórico chegou ao teto de {db.MAX_EXECUCOES_ENVIO} execuções para envio "
    "pelo painel, e nada foi gravado. No histórico de demonstração, pare o "
    f"servidor e recrie o banco data/{BANCO_DEMO.name} com "
    "python -m ops_report.web.demo."
)
ENVIO_EM_ANDAMENTO = "Já há um envio em processamento. Tente de novo em instantes."
MUITOS_ENVIOS = "Muitos envios seguidos. Aguarde um minuto e tente de novo."
BANCO_OCUPADO = (
    "O histórico está em uso por outra gravação. Tente de novo em instantes."
)


class EnvioRecusado(Exception):
    """Recusa com código HTTP e mensagem fixa, sem nada do que foi enviado.

    original é o run_id da execução que já tem o mesmo conteúdo.
    """

    def __init__(self, codigo: int, mensagem: str, original: str | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.original = original


def _assinatura(segredo: str, acao: str, emitido: str) -> str:
    mensagem = f"ops-report:{acao}:{emitido}"
    return hmac.new(segredo.encode(), mensagem.encode(), hashlib.sha256).hexdigest()


def gerar_token(segredo: str, agora: float, acao: str = ACAO) -> str:
    """Horário da emissão e a assinatura dele: nada fica guardado no servidor."""
    emitido = str(int(agora))
    return f"{emitido}.{_assinatura(segredo, acao, emitido)}"


def token_valido(token: str, segredo: str, agora: float, acao: str = ACAO) -> bool:
    partes = FORMATO_TOKEN.fullmatch(token)
    if not partes:
        return False
    emitido, recebida = partes.groups()
    if not hmac.compare_digest(recebida, _assinatura(segredo, acao, emitido)):
        return False
    return 0 <= int(agora) - int(emitido) <= VALIDADE_TOKEN


def da_propria_pagina(cabecalhos: Mapping[str, str], origem: str) -> bool:
    """O pedido saiu de uma página deste painel.

    O navegador reenvia a senha do HTTP Basic até num formulário de outro
    site. O Origin é exigido e comparado com o endereço da configuração: o
    Host vem no pedido, e compará-los entre si só provaria que combinam. Um
    navegador que mande Sec-Fetch-Site precisa confirmar.
    """
    return (
        cabecalhos.get("Origin") == origem
        and cabecalhos.get("Sec-Fetch-Site", "same-origin") == "same-origin"
    )


@dataclass(frozen=True)
class Formulario:
    token: str = field(repr=False)
    nome: str = field(repr=False)
    conteudo: bytes = field(repr=False)


def _na_memoria(**_dados_da_parte) -> io.BytesIO:
    """O padrão do Werkzeug grava em disco acima de 500 kB."""
    return io.BytesIO()


def ler_formulario(environ: dict) -> Formulario:
    """Lê o token e o arquivo do corpo multipart, dentro dos tetos."""
    tipo, opcoes = parse_options_header(environ.get("CONTENT_TYPE"))
    if tipo != "multipart/form-data":
        raise EnvioRecusado(400, FORMULARIO_INVALIDO)
    leitor = MultiPartParser(
        stream_factory=_na_memoria,
        max_form_memory_size=MAX_CAMPO_FORMULARIO,
        buffer_size=BLOCO_LEITURA,
        max_form_parts=MAX_PARTES,
    )
    try:
        separador = opcoes.get("boundary", "").encode("ascii")
        if not separador:
            raise EnvioRecusado(400, FORMULARIO_INVALIDO)
        corpo = get_input_stream(environ, max_content_length=MAX_CORPO_ENVIO)
        campos, arquivos = leitor.parse(corpo, separador, get_content_length(environ))
    except RequestEntityTooLarge:
        raise EnvioRecusado(413, GRANDE_DEMAIS) from None
    except ValueError:
        raise EnvioRecusado(400, FORMULARIO_INVALIDO) from None
    if list(campos) != CAMPOS_DE_TEXTO or list(arquivos) != CAMPOS_DE_ARQUIVO:
        raise EnvioRecusado(400, FORMULARIO_INVALIDO)
    arquivo = arquivos["arquivo"]
    conteudo = arquivo.stream.read(MAX_CSV + 1)
    if len(conteudo) > MAX_CSV:
        raise EnvioRecusado(413, GRANDE_DEMAIS)
    return Formulario(campos["token"], arquivo.filename or "", conteudo)


def hash_do_conteudo(conteudo: bytes) -> str:
    """SHA-256 que não muda com o jeito de salvar o mesmo arquivo.

    Só BOM, fim de linha (CRLF e CR viram LF) e linhas vazias no fim são
    ignorados. Espaço, ordem das colunas e codificação contam.
    """
    conteudo = conteudo.removeprefix(codecs.BOM_UTF8)
    conteudo = conteudo.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(conteudo.rstrip(b"\n")).hexdigest()


def _agora() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def montar_execucao(nome: str, conteudo: bytes) -> dict:
    """Valida o CSV e monta o mesmo relatório que a CLI manda para a API."""
    if not ARQUIVO_CSV.fullmatch(nome):
        raise EnvioRecusado(400, NOME_INVALIDO)
    inicio = _agora()
    try:
        validacao = validar_conteudo(conteudo)
    except ArquivoInvalido as erro:
        # motivo é constante e coluna é do contrato: nada aqui veio do arquivo.
        onde = f", linha {erro.linha}" if erro.linha else ""
        onde += f", coluna esperada {erro.coluna}" if erro.coluna else ""
        raise EnvioRecusado(400, f"CSV recusado: {erro.motivo}{onde}.") from None
    rejeitadas, falhas = validacao.linhas_rejeitadas, len(validacao.falhas)
    contagens = Contagens(
        entregas=len(validacao.validas) + rejeitadas + falhas,
        validas=len(validacao.validas),
        rejeitadas=rejeitadas,
        falhas_tecnicas=falhas,
    )
    resumo = ResumoExecucao(
        run_id=novo_run_id(),
        inicio=inicio,
        fim=max(inicio, _agora()),
        contagens=contagens,
        status=status_da_execucao(False, contagens.ocorrencias, ()),
    )
    return validar_relatorio(montar_relatorio(resumo, validacao.rejeicoes, nome))


def gravar_execucao(config: ConfigAPI, execucao: dict, hash_conteudo: str) -> None:
    """Grava numa transação curta; recusa do banco vira mensagem fixa."""
    recebido_em = f"{_agora():{FORMATO_HORARIO_UTC}}"
    try:
        conexao = db.conectar_gravacao(config.banco, db.BUSY_TIMEOUT_ENVIO_MS)
        with contextlib.closing(conexao):
            db.gravar_envio(conexao, execucao, recebido_em, hash_conteudo)
    except db.ConteudoRepetido as erro:
        original = erro.run_id if RUN_ID.fullmatch(str(erro.run_id)) else None
        raise EnvioRecusado(409, CONTEUDO_REPETIDO, original) from None
    except db.HistoricoCheio:
        raise EnvioRecusado(409, HISTORICO_CHEIO) from None
    except sqlite3.OperationalError as erro:
        if db.banco_ocupado(erro):
            raise EnvioRecusado(503, BANCO_OCUPADO) from None
        raise


def registrar_envio(painel: Blueprint, config: ConfigAPI, limiter: Limiter) -> None:
    """Põe /enviar no painel, atrás da senha e dos limites que ele já tem."""
    # Só limita o custo: um CSV por vez ocupa CPU. Quem garante que não há
    # repetido nem estouro do teto é a transação, que vale entre processos.
    processando = threading.Lock()
    limite = limits.parse(config.limite_envio)

    def pagina(recusa: EnvioRecusado | None = None) -> Response:
        """Página do formulário, com um token novo.

        g.formulario_de_envio faz o app liberar o envio do formulário nesta
        resposta, e só nela.
        """
        g.formulario_de_envio = True
        return Response(
            render_template(
                "enviar.html",
                token=gerar_token(config.segredo_painel, time.time()),
                colunas=COLUNAS,
                max_registros=MAX_REGISTROS,
                mensagem=recusa.mensagem if recusa else None,
                original=recusa.original if recusa else None,
            ),
            status=recusa.codigo if recusa else 200,
            mimetype="text/html",
        )

    def processar() -> str:
        """Do mais barato ao mais caro: a origem vem antes de ler o corpo."""
        if not da_propria_pagina(request.headers, config.origem):
            raise EnvioRecusado(403, PEDIDO_RECUSADO)
        if not processando.acquire(blocking=False):
            raise EnvioRecusado(503, ENVIO_EM_ANDAMENTO)
        try:
            # Depois da origem: um site de fora não gasta o limite do operador.
            if not limiter.limiter.hit(limite, "envio", get_remote_address()):
                raise EnvioRecusado(429, MUITOS_ENVIOS)
            lido = ler_formulario(request.environ)
            if not token_valido(lido.token, config.segredo_painel, time.time()):
                raise EnvioRecusado(403, PEDIDO_RECUSADO)
            execucao = montar_execucao(lido.nome, lido.conteudo)
            gravar_execucao(config, execucao, hash_do_conteudo(lido.conteudo))
        finally:
            processando.release()
        return execucao["run_id"]

    @painel.get("/enviar")
    def enviar():
        # O envio só aceita a origem da configuração: quem abriu por
        # localhost vai para o endereço de onde o formulário funciona.
        if f"http://{request.host}" != config.origem:
            return redirect(config.origem + url_for("painel.enviar"))
        return pagina()

    @painel.post("/enviar")
    def receber_csv():
        try:
            run_id = processar()
        except EnvioRecusado as recusa:
            codigo = recusa.codigo
            logger.warning("envio recusado: código %d", codigo)
            if codigo == 403:
                # Sem formulário: o pedido pode não ter vindo deste painel.
                html = render_template(
                    "erro.html", codigo=403, mensagem=recusa.mensagem
                )
                return Response(html, status=403, mimetype="text/html")
            return pagina(recusa)
        logger.info("envio gravado: run_id=%s", run_id)
        # 303: recarregar a página de destino não envia o arquivo de novo.
        return redirect(url_for("painel.detalhe", run_id=run_id), 303)

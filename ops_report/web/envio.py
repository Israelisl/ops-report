"""Envio de um CSV pelo painel: a única rota do navegador que grava.

O corpo é dado não confiável. O formulário é lido na memória, com teto de
bytes, de partes e de tamanho de cada campo, e nenhum arquivo temporário.
"""

import codecs
import hashlib
import hmac
import io
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from flask import Blueprint, Response, g, redirect, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.formparser import MultiPartParser
from werkzeug.http import parse_options_header
from werkzeug.wsgi import get_content_length, get_input_stream

from ops_report.config import ConfigAPI
from ops_report.validation import COLUNAS, MAX_REGISTROS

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


class EnvioRecusado(Exception):
    """Recusa com código HTTP e mensagem fixa, sem nada do que foi enviado."""

    def __init__(self, codigo: int, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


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


def registrar_envio(painel: Blueprint, config: ConfigAPI) -> None:
    """Põe /enviar no painel, atrás da senha e dos limites que ele já tem."""

    def pagina() -> Response:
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
            ),
            mimetype="text/html",
        )

    @painel.get("/enviar")
    def enviar():
        # O envio só aceita a origem da configuração: quem abriu por
        # localhost vai para o endereço de onde o formulário funciona.
        if f"http://{request.host}" != config.origem:
            return redirect(config.origem + url_for("painel.enviar"))
        return pagina()

import argparse
import logging
import re
import smtplib
import socket
import ssl
import sys
import time
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado, ler_arquivo_comum
from ops_report.config import CAMINHO_ENV, ConfigInvalida, ConfigSMTP, carregar_smtp

logger = logging.getLogger(__name__)

TIMEOUT = 10
TENTATIVAS = 3
# Espera antes da 2ª e da 3ª tentativa.
ESPERAS = (1, 2)
MAX_BYTES_ANEXO = 10 * 1024 * 1024
# O TIMEOUT vale por operação; estes limitam a conexão inteira.
PRAZO_TOTAL = 120
MAX_BYTES_RESPOSTA = 64 * 1024
MAX_ASSUNTO = 200
MAX_CORPO = 100_000
NOME_ANEXO = re.compile(r"[A-Za-z0-9._-]{1,120}\.pdf")
MOTIVO_ASSUNTO = "assunto vazio, longo ou com caractere de controle"
MOTIVO_CORPO = "corpo acima do limite de caracteres"
MOTIVO_NOME_ANEXO = "nome do anexo fora do formato"


class MensagemInvalida(ValueError):
    """Assunto, corpo ou nome do anexo recusado antes de montar a mensagem."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def montar_mensagem(
    config: ConfigSMTP,
    assunto: str,
    corpo: str,
    anexo: bytes | None = None,
    nome_anexo: str | None = None,
) -> EmailMessage:
    """Corpo em texto puro e, se houver, o PDF como anexo (multipart).

    Remetente e destinatários vêm só da configuração. O assunto não aceita
    nenhum caractere não imprimível, então não carrega quebra de linha que
    abriria um cabeçalho novo (por exemplo, Bcc).
    """
    if not assunto or len(assunto) > MAX_ASSUNTO or not assunto.isprintable():
        raise MensagemInvalida(MOTIVO_ASSUNTO)
    if len(corpo) > MAX_CORPO:
        raise MensagemInvalida(MOTIVO_CORPO)
    if anexo is not None and not NOME_ANEXO.fullmatch(nome_anexo or ""):
        raise MensagemInvalida(MOTIVO_NOME_ANEXO)
    mensagem = EmailMessage()
    mensagem["From"] = config.remetente
    mensagem["To"] = ", ".join(config.destinatarios)
    mensagem["Subject"] = assunto
    mensagem["Date"] = formatdate(usegmt=True)
    # Sem domain, make_msgid usaria o nome da máquina.
    mensagem["Message-ID"] = make_msgid(domain=config.remetente.rpartition("@")[2])
    mensagem.set_content(corpo)
    if anexo is not None:
        mensagem.add_attachment(
            anexo, maintype="application", subtype="pdf", filename=nome_anexo
        )
    return mensagem


def _transitorio(erro: Exception) -> bool:
    if isinstance(erro, smtplib.SMTPResponseException):
        # Inclui a autenticação recusada (535), que nunca é repetida.
        return 400 <= erro.smtp_code < 500
    if isinstance(erro, ssl.SSLError):
        return False
    return isinstance(
        erro, (smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError)
    )


def _descrever(erro: Exception) -> str:
    """Tipo e código SMTP, sem o texto do servidor, que pode ecoar credencial."""
    codigo = getattr(erro, "smtp_code", None)
    return type(erro).__name__ + (f" {codigo}" if codigo else "")


class _RespostaLimitada:
    """Arquivo de leitura das respostas SMTP com prazo total e teto de bytes.

    O smtplib só tem timeout por operação e junta linhas de continuação sem
    limite: um servidor que goteja um byte por vez ou nunca termina a resposta
    prenderia o envio e a memória. Prazo e teto viram OSError, que o smtplib
    converte em SMTPServerDisconnected.
    """

    def __init__(self, conexao: socket.socket, prazo: float) -> None:
        self._conexao = conexao
        self._prazo = prazo
        self._pendente = b""
        self._lidos = 0

    def readline(self, tamanho: int) -> bytes:
        while b"\n" not in self._pendente and len(self._pendente) < tamanho:
            restante = self._prazo - time.monotonic()
            if restante <= 0:
                raise TimeoutError("prazo total do SMTP esgotado")
            self._conexao.settimeout(min(TIMEOUT, restante))
            pedaco = self._conexao.recv(4096)
            if not pedaco:
                break
            self._lidos += len(pedaco)
            if self._lidos > MAX_BYTES_RESPOSTA:
                raise ConnectionError("resposta SMTP acima do limite de bytes")
            self._pendente += pedaco
        fim = min(self._pendente.find(b"\n") + 1 or len(self._pendente), tamanho)
        linha, self._pendente = self._pendente[:fim], self._pendente[fim:]
        return linha

    def close(self) -> None:
        """O socket é fechado pelo próprio smtplib."""


def _limitar_respostas(smtp: smtplib.SMTP, prazo: float) -> None:
    # O smtplib cria o arquivo de leitura no getreply (de novo depois do
    # STARTTLS, descartando o que veio antes): trocá-lo ali cobre a saudação,
    # cada comando e a sessão cifrada.
    ler_resposta = smtp.getreply

    def getreply():
        if smtp.file is None and smtp.sock is not None:
            smtp.file = _RespostaLimitada(smtp.sock, prazo)
        return ler_resposta()

    smtp.getreply = getreply


def _transmitir(config: ConfigSMTP, mensagem: EmailMessage) -> None:
    # Sem local_hostname, o EHLO levaria o nome da máquina. Sem host, o
    # construtor não conecta: a saudação já é lida com os limites.
    dominio = config.remetente.rpartition("@")[2]
    conexao = smtplib.SMTP(local_hostname=dominio, timeout=TIMEOUT)
    _limitar_respostas(conexao, time.monotonic() + PRAZO_TOTAL)
    # O starttls confere o certificado por _host, que o smtplib só preenche
    # quando o host vai ao construtor.
    conexao._host = config.host
    with conexao as smtp:
        smtp.connect(config.host, config.porta)
        if config.tls:
            smtp.starttls(context=ssl.create_default_context())
        if config.usuario:
            smtp.login(config.usuario, config.senha)
        recusados = smtp.send_message(
            mensagem, from_addr=config.remetente, to_addrs=list(config.destinatarios)
        )
    if recusados:
        logger.warning(
            "e-mail enviado, mas %d destinatário(s) recusado(s)", len(recusados)
        )


def enviar(
    config: ConfigSMTP,
    mensagem: EmailMessage,
    *,
    esperar: Callable[[float], None] = time.sleep,
) -> bool:
    """Envia com até TENTATIVAS em erro transitório; falha vira log e False."""
    if config.usuario and not config.tls:
        logger.error("e-mail não enviado: credencial SMTP sem TLS")
        return False
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            _transmitir(config, mensagem)
        except (smtplib.SMTPException, OSError, UnicodeError) as erro:
            if not _transitorio(erro):
                logger.error("e-mail não enviado: %s", _descrever(erro))
                return False
            if tentativa == TENTATIVAS:
                logger.warning(
                    "e-mail não enviado após %d tentativas: %s",
                    TENTATIVAS,
                    _descrever(erro),
                )
                return False
            logger.warning(
                "tentativa %d de envio falhou (%s); nova tentativa em %d s",
                tentativa,
                _descrever(erro),
                ESPERAS[tentativa - 1],
            )
            esperar(ESPERAS[tentativa - 1])
        else:
            logger.info(
                "e-mail enviado a %d destinatário(s) por %s:%d",
                len(config.destinatarios),
                config.host,
                config.porta,
            )
            return True
    return False


def enviar_relatorio(
    config: ConfigSMTP,
    caminho_pdf: Path,
    assunto: str,
    corpo: str,
    *,
    esperar: Callable[[float], None] = time.sleep,
) -> bool:
    """Anexa o PDF, conferindo o tamanho antes de ler, e envia. Nunca levanta."""
    nome = caminho_pdf.name
    try:
        conteudo = ler_arquivo_comum(caminho_pdf, MAX_BYTES_ANEXO)
    except ArquivoRecusado as erro:
        logger.warning("anexo %r não enviado: %s", nome, erro.motivo)
        return False
    except OSError as erro:
        logger.warning("anexo %r não enviado: %s", nome, type(erro).__name__)
        return False
    try:
        mensagem = montar_mensagem(config, assunto, corpo, conteudo, nome)
    except MensagemInvalida as erro:
        logger.error("e-mail não enviado: %s", erro.motivo)
        return False
    return enviar(config, mensagem, esperar=esperar)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Envia um relatório PDF por e-mail")
    parser.add_argument("pdf", type=Path, help="caminho do PDF")
    parser.add_argument("--env", type=Path, default=CAMINHO_ENV, help="arquivo .env")
    try:
        args = parser.parse_args(argv)
    except SystemExit as saida:
        return 0 if saida.code == 0 else 1
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        config = carregar_smtp(args.env)
    except ConfigInvalida as erro:
        print(f"configuração inválida: {erro}", file=sys.stderr)
        return 1
    assunto = f"ops-report: {args.pdf.stem}"[:MAX_ASSUNTO]
    corpo = "Relatório diário de entregas em anexo.\n"
    return 0 if enviar_relatorio(config, args.pdf, assunto, corpo) else 1


if __name__ == "__main__":
    sys.exit(main())

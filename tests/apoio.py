import contextlib
import os
import signal
import stat
import string
from pathlib import Path


class TempoEsgotado(BaseException):
    """BaseException para nenhum "except Exception" do código engolir o estouro."""


@contextlib.contextmanager
def limite_de_tempo(segundos: float):
    """Falha o teste em vez de travar a suíte se o bloco passar do tempo.

    O sinal interrompe tanto um laço em Python quanto um open() bloqueado numa
    FIFO. Só funciona na thread principal, que é onde o unittest roda.
    """

    def estourou(_sinal, _quadro):
        raise TempoEsgotado(f"passou de {segundos} s")

    anterior = signal.signal(signal.SIGALRM, estourou)
    signal.setitimer(signal.ITIMER_REAL, segundos)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, anterior)


def _nome_em_letras(numero: int) -> str:
    letras = string.ascii_lowercase
    nome = ""
    while True:
        numero, resto = divmod(numero, len(letras))
        nome = letras[resto] + nome
        if not numero:
            return nome


def escrever_log_de_tipos_distintos(caminho: Path, tamanho: int) -> int:
    """Grava um log de exatamente tamanho bytes com um tipo de erro por linha.

    Devolve quantas linhas ERROR foram gravadas.
    """
    linhas = []
    total = 0
    while True:
        linha = f"2026-12-01 06:00:00 ERROR Tipo {_nome_em_letras(len(linhas))}: x\n"
        if total + len(linha) > tamanho:
            break
        linhas.append(linha)
        total += len(linha)
    caminho.write_text("".join(linhas) + "\n" * (tamanho - total), encoding="ascii")
    return len(linhas)


def stat_falso(caminho: Path, tamanho: int, regular: bool = True) -> os.stat_result:
    """O stat real do caminho com outro tamanho e, se pedido, modo de arquivo comum."""
    campos = list(os.stat(caminho))
    if regular:
        campos[0] = stat.S_IFREG | 0o600
    campos[6] = tamanho
    return os.stat_result(campos)


@contextlib.contextmanager
def umask(valor: int):
    anterior = os.umask(valor)
    try:
        yield
    finally:
        os.umask(anterior)

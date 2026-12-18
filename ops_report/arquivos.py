import os
import stat
from pathlib import Path
from typing import TextIO


class ArquivoRecusado(Exception):
    """O arquivo não é comum ou passa do tamanho; a mensagem é o motivo."""


def _conferir(info: os.stat_result, maximo: int) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ArquivoRecusado("não é um arquivo comum")
    if info.st_size > maximo:
        raise ArquivoRecusado(f"com {info.st_size} bytes, acima de {maximo}")


def _sem_bloquear(caminho: str, flags: int) -> int:
    return os.open(caminho, flags | os.O_NONBLOCK)


def abrir_arquivo_comum(
    caminho: Path, maximo: int, *, errors: str, newline: str | None = None
) -> TextIO:
    """Abre para leitura em UTF-8 só se for arquivo comum de até maximo bytes.

    O stat vem antes de abrir porque abrir uma FIFO bloqueia e um dispositivo
    como /dev/zero informa tamanho 0. O O_NONBLOCK cobre a troca por uma FIFO
    entre o stat e a abertura, e o fstat no descritor confere de novo o que
    foi de fato aberto. O arquivo ainda pode crescer depois: quem lê mantém
    um teto cumulativo.
    """
    _conferir(os.stat(caminho), maximo)
    arquivo = open(
        caminho, encoding="utf-8", errors=errors, newline=newline, opener=_sem_bloquear
    )
    try:
        _conferir(os.fstat(arquivo.fileno()), maximo)
    except BaseException:
        arquivo.close()
        raise
    return arquivo

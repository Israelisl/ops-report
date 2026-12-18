import contextlib
import os
import secrets
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, TextIO


class ArquivoRecusado(Exception):
    """O arquivo não é comum ou passa do tamanho; a mensagem é o motivo."""


def _conferir(info: os.stat_result, maximo: int) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ArquivoRecusado("não é um arquivo comum")
    if info.st_size > maximo:
        raise ArquivoRecusado(f"com {info.st_size} bytes, acima de {maximo}")


def sem_bloquear(caminho: str, flags: int) -> int:
    """Opener do open(): abrir uma FIFO sem quem escreva volta na hora."""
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
        caminho, encoding="utf-8", errors=errors, newline=newline, opener=sem_bloquear
    )
    try:
        _conferir(os.fstat(arquivo.fileno()), maximo)
    except BaseException:
        arquivo.close()
        raise
    return arquivo


def ler_arquivo_comum(caminho: Path, maximo: int) -> bytes:
    """Lê em bytes um arquivo comum de até maximo bytes, sem travar em FIFO."""
    with open(caminho, "rb", opener=sem_bloquear) as arquivo:
        _conferir(os.fstat(arquivo.fileno()), maximo)
        conteudo = arquivo.read(maximo + 1)
    if len(conteudo) > maximo:
        raise ArquivoRecusado(f"passou de {maximo} bytes durante a leitura")
    return conteudo


@contextlib.contextmanager
def gravacao_atomica(destino: Path) -> Iterator[BinaryIO]:
    """Entrega um temporário ao lado do destino, em 0600, e o troca pelo destino.

    O nome do temporário tem sufixo aleatório: duas gravações do mesmo destino
    não colidem e um temporário largado por processo morto não bloqueia. O
    O_CREAT | O_EXCL não segue link e levanta FileExistsError se algo já tem
    o nome sorteado, sem tocar nele. O replace() troca o próprio destino,
    mesmo que seja um link, em vez de gravar através dele. Em erro, o
    temporário só é apagado se ainda for o arquivo que este processo criou.
    """
    temporario = destino.with_name(f"{destino.name}.{secrets.token_hex(4)}.tmp")
    descritor = os.open(temporario, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    criado = os.fstat(descritor)
    try:
        with os.fdopen(descritor, "wb") as arquivo:
            yield arquivo
        os.replace(temporario, destino)
    except BaseException:
        with contextlib.suppress(OSError):
            atual = os.lstat(temporario)
            if (atual.st_dev, atual.st_ino) == (criado.st_dev, criado.st_ino):
                os.unlink(temporario)
        raise

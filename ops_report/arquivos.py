import contextlib
import errno
import os
import secrets
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, TextIO


NAO_COMUM = "não é um arquivo comum"
ACIMA_DO_LIMITE = "acima do limite de bytes"
PERMISSAO_ABERTA = "com permissão aberta para grupo ou outros"
OUTRO_DONO = "pertence a outro usuário"
CAMINHO_COM_LINK = "caminho com link ou com parte que não é pasta"
MODO_PASTA = 0o750
FLAGS_PASTA = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class ArquivoRecusado(Exception):
    """motivo é uma das constantes acima; a mensagem pode trazer o detalhe.

    Rejeição e resumo usam só o motivo. O detalhe (tamanho, permissão) serve
    para quem configura o próprio arquivo, como o .env.
    """

    def __init__(self, motivo: str, detalhe: str | None = None) -> None:
        super().__init__(detalhe or motivo)
        self.motivo = motivo


def _conferir(info: os.stat_result, maximo: int, privado: bool = False) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise ArquivoRecusado(NAO_COMUM)
    if info.st_size > maximo:
        raise ArquivoRecusado(
            ACIMA_DO_LIMITE, f"com {info.st_size} bytes, acima de {maximo}"
        )
    if privado:
        permissao = stat.S_IMODE(info.st_mode)
        if permissao & 0o077:
            raise ArquivoRecusado(
                PERMISSAO_ABERTA, f"com permissão {permissao:04o}; use chmod 600"
            )
        if info.st_uid != os.getuid():
            raise ArquivoRecusado(OUTRO_DONO)


def _sem_bloquear_nem_seguir_link(caminho: str, flags: int) -> int:
    """Opener do open(): FIFO sem quem escreva volta na hora; link dá ELOOP."""
    return os.open(caminho, flags | os.O_NONBLOCK | os.O_NOFOLLOW)


def abrir_arquivo_comum(
    caminho: Path, maximo: int, *, errors: str, newline: str | None = None
) -> TextIO:
    """Abre para leitura em UTF-8 só se for arquivo comum de até maximo bytes.

    O lstat vem antes de abrir porque abrir uma FIFO bloqueia, um dispositivo
    como /dev/zero informa tamanho 0 e um link levaria a outro arquivo. O
    O_NONBLOCK e o O_NOFOLLOW cobrem a troca por FIFO ou link entre o lstat e
    a abertura, e o fstat no descritor confere de novo o que foi de fato
    aberto. O arquivo ainda pode crescer depois: quem lê mantém um teto
    cumulativo.
    """
    _conferir(os.lstat(caminho), maximo)
    arquivo = open(
        caminho,
        encoding="utf-8",
        errors=errors,
        newline=newline,
        opener=_sem_bloquear_nem_seguir_link,
    )
    try:
        _conferir(os.fstat(arquivo.fileno()), maximo)
    except BaseException:
        arquivo.close()
        raise
    return arquivo


def ler_arquivo_comum(caminho: Path, maximo: int, *, privado: bool = False) -> bytes:
    """Lê em bytes um arquivo comum de até maximo bytes; o único leitor binário.

    O lstat vem antes de abrir: FIFO, dispositivo e link são recusados sem
    abrir. O O_NOFOLLOW e o O_NONBLOCK cobrem a troca por link ou FIFO entre o
    lstat e a abertura, e o fstat confere o descritor de fato aberto. A leitura
    para em maximo + 1 bytes, o que recusa o arquivo que cresceu depois. Com
    privado, exige dono igual ao usuário e nenhuma permissão de grupo ou outros.
    """
    _conferir(os.lstat(caminho), maximo, privado)
    with open(caminho, "rb", opener=_sem_bloquear_nem_seguir_link) as arquivo:
        _conferir(os.fstat(arquivo.fileno()), maximo, privado)
        conteudo = arquivo.read(maximo + 1)
    if len(conteudo) > maximo:
        raise ArquivoRecusado(
            ACIMA_DO_LIMITE, f"passou de {maximo} bytes durante a leitura"
        )
    return conteudo


def _abrir_parte(pasta: int, parte: str, criar: bool) -> int:
    try:
        try:
            return os.open(parte, FLAGS_PASTA, dir_fd=pasta)
        except FileNotFoundError:
            if not criar:
                raise
        with contextlib.suppress(FileExistsError):
            os.mkdir(parte, mode=MODO_PASTA, dir_fd=pasta)
        return os.open(parte, FLAGS_PASTA, dir_fd=pasta)
    except OSError as erro:
        if erro.errno in (errno.ENOTDIR, errno.ELOOP):
            raise ArquivoRecusado(CAMINHO_COM_LINK) from None
        raise


@contextlib.contextmanager
def abrir_pasta(
    pasta: Path, *, criar: bool = False, dentro: int | None = None
) -> Iterator[int]:
    """Entrega o descritor da pasta, aberta parte a parte sem seguir link.

    Sem dentro, o caminho parte de / (o relativo, da pasta atual). Com dentro,
    é relativo a esse descritor e não pode ter .. nem ser absoluto. Link ou
    arquivo em qualquer parte é recusado. Com criar, as partes que faltam são
    criadas em 0750 pelo descritor da parte anterior. Quem grava ou lê pelo
    descritor continua na pasta aberta, mesmo que o caminho seja trocado
    depois.
    """
    if dentro is None:
        partes = Path(os.path.abspath(pasta)).parts[1:]
        atual = os.open("/", FLAGS_PASTA)
    else:
        partes = Path(pasta).parts
        if not partes or pasta.is_absolute() or ".." in partes:
            raise ValueError("subpasta precisa ser relativa e sem ..")
        atual = os.dup(dentro)
    try:
        for parte in partes:
            proxima = _abrir_parte(atual, parte, criar)
            os.close(atual)
            atual = proxima
        yield atual
    finally:
        os.close(atual)


def criar_pastas(pasta: Path) -> None:
    """Cria em 0750 a pasta e as ancestrais que faltam; as que existem não mudam."""
    for parte in reversed([pasta, *pasta.parents]):
        if not parte.exists():
            parte.mkdir(mode=MODO_PASTA, exist_ok=True)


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

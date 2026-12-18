import contextlib
import errno
import fcntl
import os
import secrets
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, TextIO


NAO_COMUM = "não é um arquivo comum"
ACIMA_DO_LIMITE = "acima do limite de bytes"
PERMISSAO_ABERTA = "com permissão aberta para grupo ou outros"
OUTRO_DONO = "pertence a outro usuário"
CAMINHO_COM_LINK = "caminho com link simbólico ou com parte que não é pasta"
PASTA_ABERTA = (
    "pasta com permissão aberta para grupo ou outros; feche com chmod 700 data"
)
PASTA_COM_ESCRITA = (
    "pasta com escrita para grupo ou outros; tire com chmod go-w na pasta"
)
PASTA_DE_OUTRO = "pasta pertence a outro usuário"
MODO_PASTA = 0o750
MODO_DATA = 0o700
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


FLAGS_LEITURA = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC


def _abrir_para_ler(caminho: Path, maximo: int, privado: bool = False) -> int:
    """Abre o arquivo pelo descritor da pasta e devolve o descritor conferido.

    A pasta é aberta parte a parte sem seguir link. O lstat vem antes de abrir
    porque abrir uma FIFO bloqueia, um dispositivo como /dev/zero informa
    tamanho 0 e um link levaria a outro arquivo. O O_NONBLOCK e o O_NOFOLLOW
    cobrem a troca por FIFO ou link entre o lstat e a abertura, e o fstat
    confere de novo o que foi de fato aberto.
    """
    with abrir_pasta(caminho.parent) as pasta:
        _conferir(os.lstat(caminho.name, dir_fd=pasta), maximo, privado)
        descritor = os.open(caminho.name, FLAGS_LEITURA, dir_fd=pasta)
    try:
        _conferir(os.fstat(descritor), maximo, privado)
    except BaseException:
        os.close(descritor)
        raise
    return descritor


def abrir_arquivo_comum(
    caminho: Path, maximo: int, *, errors: str, newline: str | None = None
) -> TextIO:
    """Abre para leitura em UTF-8 só se for arquivo comum de até maximo bytes.

    O arquivo ainda pode crescer depois de aberto: quem lê mantém um teto
    cumulativo.
    """
    descritor = _abrir_para_ler(caminho, maximo)
    return open(descritor, encoding="utf-8", errors=errors, newline=newline)


def ler_arquivo_comum(caminho: Path, maximo: int, *, privado: bool = False) -> bytes:
    """Lê em bytes um arquivo comum de até maximo bytes; o único leitor binário.

    A leitura para em maximo + 1 bytes, o que recusa o arquivo que cresceu
    depois. Com privado, exige dono igual ao usuário e nenhuma permissão de
    grupo ou outros.
    """
    with open(_abrir_para_ler(caminho, maximo, privado), "rb") as arquivo:
        conteudo = arquivo.read(maximo + 1)
    if len(conteudo) > maximo:
        raise ArquivoRecusado(
            ACIMA_DO_LIMITE, f"passou de {maximo} bytes durante a leitura"
        )
    return conteudo


FLAGS_ANEXAR = (
    os.O_WRONLY
    | os.O_APPEND
    | os.O_CREAT
    | os.O_NONBLOCK
    | os.O_NOFOLLOW
    | os.O_CLOEXEC
)


def abrir_para_anexar(caminho: Path) -> TextIO:
    """Abre o arquivo para acrescentar texto, criando-o em 0600; o do log.

    A pasta é aberta parte a parte sem seguir link. Como na leitura, o lstat
    vem antes de abrir e o fstat confere o que foi aberto: link, FIFO, pasta
    ou arquivo de outro usuário são recusados sem escrever nada. Um arquivo
    já existente com permissão aberta volta a 0600.
    """
    with abrir_pasta(caminho.parent) as pasta:
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(os.lstat(caminho.name, dir_fd=pasta).st_mode):
                raise ArquivoRecusado(NAO_COMUM)
        try:
            descritor = os.open(caminho.name, FLAGS_ANEXAR, 0o600, dir_fd=pasta)
        except OSError as erro:
            if erro.errno in (errno.ELOOP, errno.EISDIR, errno.ENXIO):
                raise ArquivoRecusado(NAO_COMUM) from None
            raise
    try:
        info = os.fstat(descritor)
        if not stat.S_ISREG(info.st_mode):
            raise ArquivoRecusado(NAO_COMUM)
        if info.st_uid != os.getuid():
            raise ArquivoRecusado(OUTRO_DONO)
        os.fchmod(descritor, 0o600)
        os.set_blocking(descritor, True)
    except BaseException:
        os.close(descritor)
        raise
    return open(descritor, "a", encoding="utf-8", errors="backslashreplace")


def _abrir_parte(pasta: int, parte: str, criar: bool, modo: int) -> int:
    try:
        try:
            return os.open(parte, FLAGS_PASTA, dir_fd=pasta)
        except FileNotFoundError:
            if not criar:
                raise
        with contextlib.suppress(FileExistsError):
            os.mkdir(parte, mode=modo, dir_fd=pasta)
        return os.open(parte, FLAGS_PASTA, dir_fd=pasta)
    except OSError as erro:
        if erro.errno in (errno.ENOTDIR, errno.ELOOP):
            raise ArquivoRecusado(CAMINHO_COM_LINK) from None
        raise


@contextlib.contextmanager
def abrir_pasta(
    pasta: Path,
    *,
    criar: bool = False,
    dentro: int | None = None,
    modo: int = MODO_PASTA,
    privada: bool = False,
    propria: bool = False,
) -> Iterator[int]:
    """Entrega o descritor da pasta, aberta parte a parte sem seguir link.

    Sem dentro, o caminho parte de / (o relativo, da pasta atual). Com dentro,
    é relativo a esse descritor e não pode ter .. nem ser absoluto. Link ou
    arquivo em qualquer parte é recusado. Com criar, as partes que faltam são
    criadas com modo (0750 por padrão) pelo descritor da parte anterior. Quem grava ou lê pelo
    descritor continua na pasta aberta, mesmo que o caminho seja trocado
    depois.

    Com privada (data/) ou propria (subpastas), a pasta final é conferida
    pelo fstat do descritor aberto: precisa ser do usuário efetivo e, com
    privada, sem nenhuma permissão para grupo ou outros; com propria, sem
    escrita para eles. A recusa não muda o modo: quem decide é o operador.
    As partes intermediárias (/home, /tmp) não são conferidas.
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
            proxima = _abrir_parte(atual, parte, criar, modo)
            os.close(atual)
            atual = proxima
        if privada or propria:
            _conferir_pasta(atual, privada)
        yield atual
    finally:
        os.close(atual)


def _conferir_pasta(descritor: int, privada: bool) -> None:
    info = os.fstat(descritor)
    if info.st_uid != os.geteuid():
        raise ArquivoRecusado(OUTRO_DONO, PASTA_DE_OUTRO)
    if privada and stat.S_IMODE(info.st_mode) & 0o077:
        raise ArquivoRecusado(PERMISSAO_ABERTA, PASTA_ABERTA)
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise ArquivoRecusado(PERMISSAO_ABERTA, PASTA_COM_ESCRITA)


def _conferir_nome(nome: str) -> None:
    if nome in ("", ".", "..") or "/" in nome or "\0" in nome:
        raise ValueError("nome de arquivo inválido para gravação")


@contextlib.contextmanager
def travar(pasta: int, nome: str) -> Iterator[None]:
    """Segura um flock exclusivo no arquivo nome da pasta aberta até o fim do bloco.

    O arquivo é criado em 0600 sem seguir link e conferido com fstat; link,
    pasta ou outro tipo viram ArquivoRecusado(NAO_COMUM). Trava já ocupada
    levanta BlockingIOError na hora, sem esperar.
    """
    _conferir_nome(nome)
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        descritor = os.open(nome, flags, 0o600, dir_fd=pasta)
    except OSError as erro:
        if erro.errno in (errno.ELOOP, errno.EISDIR):
            raise ArquivoRecusado(NAO_COMUM) from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(descritor).st_mode):
            raise ArquivoRecusado(NAO_COMUM)
        fcntl.flock(descritor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descritor)


def preparar_arquivo_privado(pasta: int, nome: str) -> None:
    """Garante o arquivo nome da pasta aberta como arquivo comum, do usuário, em 0600.

    Para arquivo que outra biblioteca abre pelo caminho (o banco SQLite, que
    copia este modo para os arquivos -wal e -shm). Cria vazio se falta, sem
    seguir link, e confere pelo fstat do descritor: link, pasta, FIFO ou
    arquivo de outro dono viram ArquivoRecusado sem mudar o modo. Quem abre
    pelo caminho depois depende da pasta ser privada (abrir_pasta com
    privada=True): só o próprio usuário consegue trocar o arquivo nesse meio.
    """
    _conferir_nome(nome)
    flags = os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        descritor = os.open(nome, flags, 0o600, dir_fd=pasta)
    except OSError as erro:
        if erro.errno in (errno.ELOOP, errno.EISDIR):
            raise ArquivoRecusado(NAO_COMUM) from None
        raise
    try:
        info = os.fstat(descritor)
        if not stat.S_ISREG(info.st_mode):
            raise ArquivoRecusado(NAO_COMUM)
        if info.st_uid != os.geteuid():
            raise ArquivoRecusado(OUTRO_DONO)
        os.fchmod(descritor, 0o600)
    finally:
        os.close(descritor)


def trocar_pasta(
    pasta: int, nova: str, destino: str, antiga: str, modo: int = MODO_PASTA
) -> bool:
    """Põe a subpasta nova no lugar de destino, tudo pelo descritor de pasta.

    A nova, montada fechada (0700), recebe modo pelo próprio descritor e só
    então entra; link no lugar dela é recusado sem mexer em nada. O destino
    atual, se existe, sai antes para antiga, que quem chama apaga depois.
    Entre as duas trocas destino não existe; se a nova não entra, a atual
    volta para o lugar. Devolve se havia destino.
    """
    for nome in (nova, destino, antiga):
        _conferir_nome(nome)
    descritor = _abrir_parte(pasta, nova, False, modo)
    try:
        os.fchmod(descritor, modo)
    finally:
        os.close(descritor)
    try:
        os.rename(destino, antiga, src_dir_fd=pasta, dst_dir_fd=pasta)
        havia = True
    except FileNotFoundError:
        havia = False
    try:
        os.rename(nova, destino, src_dir_fd=pasta, dst_dir_fd=pasta)
    except BaseException:
        if havia:
            with contextlib.suppress(OSError):
                os.rename(antiga, destino, src_dir_fd=pasta, dst_dir_fd=pasta)
        raise
    return havia


def remover_pasta(pasta: int, nome: str) -> None:
    """Apaga a subpasta nome e tudo dentro dela, pelo descritor de pasta.

    O rmtree com dir_fd abre cada parte sem seguir link e confere com fstat:
    um link dentro da árvore é apagado sem tocar no alvo, e o próprio nome
    sendo link é recusado.
    """
    _conferir_nome(nome)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("rmtree sem proteção contra troca por link")

    def recusar_link(funcao, _caminho, erro):
        if funcao is os.path.islink:
            raise ArquivoRecusado(CAMINHO_COM_LINK) from None
        raise erro

    shutil.rmtree(nome, dir_fd=pasta, onexc=recusar_link)


@contextlib.contextmanager
def gravacao_atomica(pasta: int, nome: str) -> Iterator[BinaryIO]:
    """Entrega um temporário em 0600 na pasta aberta e o troca pelo destino.

    Tudo é relativo ao descritor da pasta (abrir_pasta): trocar o caminho da
    pasta por um link depois de aberta não desvia a gravação. O nome do
    temporário tem sufixo aleatório: duas gravações do mesmo destino não
    colidem e um temporário largado por processo morto não bloqueia. O
    O_CREAT | O_EXCL não segue link e levanta FileExistsError se algo já tem o
    nome sorteado, sem tocar nele. O replace() troca o próprio destino, mesmo
    que seja um link, em vez de gravar através dele. Em erro, o temporário só
    é apagado se ainda for o arquivo que este processo criou.
    """
    _conferir_nome(nome)
    temporario = f"{nome}.{secrets.token_hex(4)}.tmp"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    descritor = os.open(temporario, flags, 0o600, dir_fd=pasta)
    criado = os.fstat(descritor)
    try:
        with os.fdopen(descritor, "wb") as arquivo:
            yield arquivo
        os.replace(temporario, nome, src_dir_fd=pasta, dst_dir_fd=pasta)
    except BaseException:
        with contextlib.suppress(OSError):
            atual = os.lstat(temporario, dir_fd=pasta)
            if (atual.st_dev, atual.st_ino) == (criado.st_dev, criado.st_ino):
                os.unlink(temporario, dir_fd=pasta)
        raise

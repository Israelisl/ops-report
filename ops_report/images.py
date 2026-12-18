import io
import logging
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ops_report.arquivos import (
    MODO_PASTA,
    ArquivoRecusado,
    abrir_pasta,
    criar_pastas,
    gravacao_atomica,
    ler_arquivo_comum,
)
from ops_report.validation import FOTO

logger = logging.getLogger(__name__)

MAX_BYTES_IMAGEM = 10 * 1024 * 1024
MAX_FOTOS = 1000
MAX_LINHAS_LOG = 100
MOTIVO_LIMITE_FOTOS = "limite de fotos por execução"
# Cerca de 24 megapixels, folga para foto de celular. Acima disso o Pillow avisa
# (DecompressionBombWarning) e, acima do dobro, recusa (DecompressionBombError).
MAX_PIXELS = 24_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

FORMATO_DA_EXTENSAO = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
FORMATOS_ACEITOS = ("JPEG", "PNG")
LADO_MAXIMO = 1600
LADO_MINIATURA = 200
QUALIDADE_JPEG = 85


class ImagemInvalida(Exception):
    """A imagem não pode ser usada; a mensagem é o motivo da rejeição."""


@dataclass(frozen=True)
class ImagemProcessada:
    nome: str
    imagem: Path
    miniatura: Path


@dataclass(frozen=True)
class RejeicaoImagem:
    nome: str
    motivo: str


@dataclass
class ResultadoImagens:
    processadas: list[ImagemProcessada] = field(default_factory=list)
    rejeicoes: list[RejeicaoImagem] = field(default_factory=list)


def resolver_caminho(pasta: Path, nome: str) -> Path:
    """Devolve o caminho real da foto, garantido dentro da pasta de imagens.

    O nome passa pela mesma regex do CSV, e o resolve() segue links simbólicos:
    um link que aponte para fora da pasta também é recusado.
    """
    if not FOTO.fullmatch(nome):
        raise ImagemInvalida("nome inválido")
    base = pasta.resolve()
    caminho = (base / nome).resolve()
    if not caminho.is_relative_to(base):
        raise ImagemInvalida("caminho fora da pasta de imagens")
    if not caminho.is_file():
        raise ImagemInvalida("arquivo não encontrado")
    return caminho


def _abrir_e_carregar(arquivo, extensao: str) -> Image.Image:
    # Image.open só lê o cabeçalho; os pixels são decodificados no load().
    imagem = Image.open(arquivo, formats=FORMATOS_ACEITOS)
    if imagem.format != FORMATO_DA_EXTENSAO.get(extensao):
        raise ImagemInvalida("extensão não confere com o conteúdo")
    largura, altura = imagem.size
    if largura * altura > MAX_PIXELS:
        raise ImagemInvalida("acima do limite de pixels")
    imagem.load()
    return imagem


def abrir_imagem(caminho: Path) -> Image.Image:
    """Abre a foto e devolve a imagem com os pixels já carregados em memória.

    Antes de decodificar qualquer pixel confere, nesta ordem: tamanho em bytes,
    formato real pelo conteúdo, extensão compatível e número de pixels. A
    leitura passa por arquivos.ler_arquivo_comum: se a foto virou FIFO ou link
    depois do is_file(), ela é recusada sem bloquear.
    """
    try:
        conteudo = ler_arquivo_comum(caminho, MAX_BYTES_IMAGEM)
    except ArquivoRecusado as erro:
        raise ImagemInvalida(erro.motivo) from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            return _abrir_e_carregar(io.BytesIO(conteudo), caminho.suffix.lower())
    except (Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise ImagemInvalida(
            "acima do limite de pixels (bomba de descompressão)"
        ) from None
    except UnidentifiedImageError:
        raise ImagemInvalida("conteúdo não é JPEG nem PNG") from None
    except (OSError, SyntaxError, ValueError):
        raise ImagemInvalida("imagem corrompida") from None


def para_rgb(imagem: Image.Image) -> Image.Image:
    """Converte para RGB, pondo fundo branco onde a imagem é transparente.

    Sem isso, o JPEG (que não tem canal alfa) mostraria preto ou lixo de cor
    onde era transparente.
    """
    transparente = imagem.mode in ("RGBA", "LA", "PA") or (
        imagem.mode == "P" and "transparency" in imagem.info
    )
    if not transparente:
        return imagem.convert("RGB")
    rgba = imagem.convert("RGBA")
    fundo = Image.new("RGB", rgba.size, "white")
    fundo.paste(rgba, mask=rgba.getchannel("A"))
    return fundo


def _gravar(imagem: Image.Image, lado: int, destino: Path) -> None:
    copia = imagem.copy()
    copia.thumbnail((lado, lado))
    try:
        with (
            abrir_pasta(destino.parent) as pasta,
            gravacao_atomica(pasta, destino.name) as arquivo,
        ):
            copia.save(arquivo, "JPEG", quality=QUALIDADE_JPEG, optimize=True)
    except FileExistsError:
        raise ImagemInvalida("temporário da saída já existe") from None


def _processar(
    origem: Path, nome: str, saida: Path, saidas_usadas: set[str]
) -> ImagemProcessada:
    caminho = resolver_caminho(origem, nome)
    destino = saida / Path(nome).with_suffix(".jpg").name
    if destino.name in saidas_usadas:
        raise ImagemInvalida("saída já usada por outra foto")
    miniatura = saida / "miniaturas" / destino.name
    with abrir_imagem(caminho) as imagem:
        rgb = para_rgb(imagem)
    _gravar(rgb, LADO_MAXIMO, destino)
    try:
        _gravar(rgb, LADO_MINIATURA, miniatura)
    except BaseException:
        # Tudo ou nada: sem a miniatura, o JPEG já gravado também sai.
        destino.unlink(missing_ok=True)
        raise
    saidas_usadas.add(destino.name)
    return ImagemProcessada(nome, destino, miniatura)


def _rejeitar(resultado: ResultadoImagens, nome: str, motivo: str) -> None:
    if len(resultado.rejeicoes) < MAX_LINHAS_LOG:
        logger.warning("foto %r rejeitada: %s", nome, motivo)
    resultado.rejeicoes.append(RejeicaoImagem(nome, motivo))


def processar_imagens(origem: Path, nomes: list[str], saida: Path) -> ResultadoImagens:
    """Gera em saida um JPEG reduzido e uma miniatura de cada foto da lista.

    Os originais só são lidos. Cada foto recusada vira uma rejeição registrada
    e o lote segue até o fim. Acima de MAX_FOTOS, as demais são rejeitadas sem
    tocar no disco, com um único aviso no log. Levanta ValueError se as pastas se misturarem.
    """
    base, saida = origem.resolve(), saida.resolve()
    if base.is_relative_to(saida) or saida.is_relative_to(base):
        raise ValueError("a pasta de saída não pode conter nem estar na de origem")
    miniaturas = saida / "miniaturas"
    criar_pastas(saida)
    miniaturas.mkdir(mode=MODO_PASTA, exist_ok=True)
    if miniaturas.is_symlink() or not miniaturas.is_dir():
        raise ValueError("a pasta de miniaturas não pode ser link nem arquivo")

    resultado = ResultadoImagens()
    saidas_usadas: set[str] = set()
    unicos = list(dict.fromkeys(nomes))
    for nome in unicos[:MAX_FOTOS]:
        try:
            processada = _processar(base, nome, saida, saidas_usadas)
        except ImagemInvalida as erro:
            _rejeitar(resultado, nome, str(erro))
            continue
        except Exception as erro:  # noqa: BLE001 - nenhuma foto derruba o lote
            _rejeitar(resultado, nome, f"erro inesperado: {type(erro).__name__}")
            continue
        resultado.processadas.append(processada)
    if (excedente := len(resultado.rejeicoes) - MAX_LINHAS_LOG) > 0:
        logger.warning(
            "%d foto(s) rejeitada(s) sem linha própria no log: teto de %d",
            excedente,
            MAX_LINHAS_LOG,
        )
    for nome in unicos[MAX_FOTOS:]:
        resultado.rejeicoes.append(RejeicaoImagem(nome, MOTIVO_LIMITE_FOTOS))
    if len(unicos) > MAX_FOTOS:
        logger.warning(
            "%d foto(s) rejeitada(s): %s", len(unicos) - MAX_FOTOS, MOTIVO_LIMITE_FOTOS
        )
    return resultado

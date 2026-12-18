import os
import stat
import warnings
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ops_report.validation import FOTO

MAX_BYTES_IMAGEM = 10 * 1024 * 1024
# Cerca de 24 megapixels, folga para foto de celular. Acima disso o Pillow avisa
# (DecompressionBombWarning) e, acima do dobro, recusa (DecompressionBombError).
MAX_PIXELS = 24_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

FORMATO_DA_EXTENSAO = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
FORMATOS_ACEITOS = ("JPEG", "PNG")


class ImagemInvalida(Exception):
    """A imagem não pode ser usada; a mensagem é o motivo da rejeição."""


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
        raise ImagemInvalida(
            f"extensão {extensao} não confere com o conteúdo {imagem.format}"
        )
    largura, altura = imagem.size
    if largura * altura > MAX_PIXELS:
        raise ImagemInvalida(f"{largura}x{altura} acima do limite de pixels")
    imagem.load()
    return imagem


def abrir_imagem(caminho: Path) -> Image.Image:
    """Abre a foto e devolve a imagem com os pixels já carregados em memória.

    Antes de decodificar qualquer pixel confere, nesta ordem: tamanho em bytes,
    formato real pelo conteúdo, extensão compatível e número de pixels.
    """
    with caminho.open("rb") as arquivo:
        info = os.fstat(arquivo.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ImagemInvalida("não é um arquivo comum")
        if info.st_size > MAX_BYTES_IMAGEM:
            raise ImagemInvalida(
                f"arquivo com {info.st_size} bytes, acima de {MAX_BYTES_IMAGEM}"
            )
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                return _abrir_e_carregar(arquivo, caminho.suffix.lower())
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            raise ImagemInvalida(
                "acima do limite de pixels (bomba de descompressão)"
            ) from None
        except UnidentifiedImageError:
            raise ImagemInvalida("conteúdo não é JPEG nem PNG") from None
        except (OSError, SyntaxError, ValueError):
            raise ImagemInvalida("imagem corrompida") from None

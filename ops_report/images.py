import contextlib
import io
import logging
import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ops_report.arquivos import (
    ArquivoRecusado,
    abrir_pasta,
    gravacao_atomica,
    ler_arquivo_comum,
)
from ops_report.validation import FOTO

logger = logging.getLogger(__name__)

MAX_BYTES_IMAGEM = 10 * 1024 * 1024
MAX_FOTOS = 1000
MAX_LINHAS_LOG = 100
MOTIVO_LIMITE_FOTOS = "limite de fotos por execução"
MOTIVO_ERRO_INESPERADO = "erro inesperado"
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
    """A imagem não pode ser usada; motivo é o texto constante da rejeição."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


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


def _gravar(imagem: Image.Image, lado: int, pasta: int, nome: str) -> None:
    copia = imagem.copy()
    # O Pillow regrava o comentário do JPEG de entrada (texto não confiável);
    # a saída não leva nenhum metadado da foto original.
    copia.info.clear()
    copia.thumbnail((lado, lado))
    try:
        with gravacao_atomica(pasta, nome) as arquivo:
            copia.save(arquivo, "JPEG", quality=QUALIDADE_JPEG, optimize=True)
    except FileExistsError:
        raise ImagemInvalida("temporário da saída já existe") from None


def _processar(
    origem: Path,
    nome: str,
    saida: Path,
    pastas: tuple[int, int],
    saidas_usadas: set[str],
) -> ImagemProcessada:
    pasta_saida, pasta_miniaturas = pastas
    caminho = resolver_caminho(origem, nome)
    destino = saida / Path(nome).with_suffix(".jpg").name
    if destino.name in saidas_usadas:
        raise ImagemInvalida("saída já usada por outra foto")
    miniatura = saida / "miniaturas" / destino.name
    with abrir_imagem(caminho) as imagem:
        rgb = para_rgb(imagem)
    _gravar(rgb, LADO_MAXIMO, pasta_saida, destino.name)
    try:
        _gravar(rgb, LADO_MINIATURA, pasta_miniaturas, miniatura.name)
    except BaseException:
        # Tudo ou nada: sem a miniatura, o JPEG já gravado também sai.
        with contextlib.suppress(FileNotFoundError):
            os.unlink(destino.name, dir_fd=pasta_saida)
        raise
    saidas_usadas.add(destino.name)
    return ImagemProcessada(nome, destino, miniatura)


def _rejeitar(
    resultado: ResultadoImagens, nome: str, motivo: str, tipo: str = ""
) -> None:
    """tipo é o nome da classe da exceção inesperada; vai só para o log."""
    if len(resultado.rejeicoes) < MAX_LINHAS_LOG:
        sufixo = f" ({tipo})" if tipo else ""
        logger.warning("foto %r rejeitada: %s%s", nome, motivo, sufixo)
    resultado.rejeicoes.append(RejeicaoImagem(nome, motivo))


def processar_imagens(origem: Path, nomes: list[str], saida: Path) -> ResultadoImagens:
    """Gera em saida um JPEG reduzido e uma miniatura de cada foto da lista.

    Os originais só são lidos. Cada foto recusada vira uma rejeição registrada
    e o lote segue até o fim. Acima de MAX_FOTOS, as demais são rejeitadas sem
    tocar no disco, com um único aviso no log. A saída e as miniaturas são
    abertas uma vez, e toda gravação e remoção usa esses descritores. Levanta
    ValueError se as pastas se misturarem ou se houver link no caminho delas.
    """
    base, saida = origem.resolve(), saida.resolve()
    if base.is_relative_to(saida) or saida.is_relative_to(base):
        raise ValueError("a pasta de saída não pode conter nem estar na de origem")
    with contextlib.ExitStack() as pilha:
        try:
            pasta_saida = pilha.enter_context(abrir_pasta(saida, criar=True))
            pasta_miniaturas = pilha.enter_context(
                abrir_pasta(Path("miniaturas"), criar=True, dentro=pasta_saida)
            )
        except ArquivoRecusado:
            raise ValueError(
                "a pasta de saída e a de miniaturas não podem ser link nem arquivo"
            ) from None
        except OSError as erro:
            raise ValueError(
                f"a pasta de saída não pôde ser aberta: {type(erro).__name__}"
            ) from None
        return _processar_todas(base, nomes, saida, (pasta_saida, pasta_miniaturas))


def _processar_todas(
    base: Path, nomes: list[str], saida: Path, pastas: tuple[int, int]
) -> ResultadoImagens:
    resultado = ResultadoImagens()
    saidas_usadas: set[str] = set()
    unicos = list(dict.fromkeys(nomes))
    for nome in unicos[:MAX_FOTOS]:
        try:
            processada = _processar(base, nome, saida, pastas, saidas_usadas)
        except ImagemInvalida as erro:
            _rejeitar(resultado, nome, erro.motivo)
            continue
        except Exception as erro:  # noqa: BLE001 - nenhuma foto derruba o lote
            _rejeitar(resultado, nome, MOTIVO_ERRO_INESPERADO, type(erro).__name__)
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

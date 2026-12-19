import csv
import io
import logging
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TextIO

from ops_report.arquivos import ArquivoRecusado, abrir_arquivo_comum
from ops_report.models import (
    ID,
    NF,
    NUMERO,
    STATUS_PERMITIDOS,
    TAMANHO_VALOR_REJEICAO,
    Entrega,
    Rejeicao,
    data_valida,
    placa_valida,
)

logger = logging.getLogger(__name__)

COLUNAS = tuple(campo.name for campo in fields(Entrega))
MAX_BYTES_CSV = 5 * 1024 * 1024
MAX_LINHAS_CSV = 10_000
# Teto do conteúdo enviado pelo navegador: conta registros, não linhas físicas,
# porque um campo entre aspas pode ter quebra de linha.
MAX_REGISTROS = 5_000
MAX_LINHAS_LOG = 100
MOTIVO_COLUNAS = f"esperadas {len(COLUNAS)} colunas"
MOTIVO_MALFORMADA = "linha malformada"
MOTIVO_ERRO_INESPERADO = "erro inesperado"

# Teto contra campo gigante, checado antes de qualquer regex. O formato exato de
# cada campo fica com a regex.
TAMANHO_MAXIMO = {
    "id": 40,
    "data": 40,
    "placa": 40,
    "motorista": 60,
    "origem": 60,
    "destino": 60,
    "nf": 40,
    "peso_kg": 40,
    "valor_frete": 40,
    "status": 40,
    "foto_comprovante": 100,
}

STATUS = re.compile(r"[a-z_]{1,20}")
FOTO = re.compile(r"[A-Za-z0-9_-]{1,63}\.(?:jpg|jpeg|png)")
# Letra é qualquer caractere de palavra que não seja dígito nem "_", o que inclui
# as acentuadas. Entre duas palavras vem um separador: ".", "'", "-", " " ou ". ".
_LETRA = r"[^\W\d_]"
MOTORISTA = re.compile(rf"{_LETRA}+(?:(?:[.'-]|\.? ){_LETRA}+)*\.?")
CONTROLE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Controle, formatação (U+202E inverte a direção do texto, U+200B tem largura
# zero), separador de linha e de parágrafo, uso privado e não atribuído.
CATEGORIAS_INVISIVEIS = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cn"})
# Com errors="surrogateescape", cada byte que não é UTF-8 válido vira um
# caractere entre U+DC80 e U+DCFF, e a leitura segue até o fim do arquivo.
BYTE_INVALIDO = re.compile("[\udc80-\udcff]")


class ArquivoInvalido(Exception):
    """O arquivo inteiro não pode ser processado (tamanho, linhas ou cabeçalho).

    coluna é sempre um nome de COLUNAS, nunca o que veio no arquivo.
    """

    def __init__(
        self, motivo: str, linha: int | None = None, coluna: str | None = None
    ) -> None:
        super().__init__(motivo)
        self.motivo = motivo
        self.linha = linha
        self.coluna = coluna


@dataclass(frozen=True)
class FalhaTecnica:
    linha: int
    motivo: str


@dataclass
class ResultadoValidacao:
    validas: list[Entrega] = field(default_factory=list)
    rejeicoes: list[Rejeicao] = field(default_factory=list)
    falhas: list[FalhaTecnica] = field(default_factory=list)

    @property
    def linhas_rejeitadas(self) -> int:
        return len({rejeicao.linha for rejeicao in self.rejeicoes})


def _formato_valido(campo: str, valor: str) -> bool:
    match campo:
        case "id":
            return bool(ID.fullmatch(valor))
        case "data":
            return data_valida(valor)
        case "placa":
            return placa_valida(valor)
        case "motorista":
            return len(valor) >= 2 and bool(MOTORISTA.fullmatch(valor))
        case "origem" | "destino":
            return bool(valor.strip())
        case "nf":
            return bool(NF.fullmatch(valor))
        case "peso_kg" | "valor_frete":
            return bool(NUMERO.fullmatch(valor))
        case "status":
            return bool(STATUS.fullmatch(valor))
        case "foto_comprovante":
            return valor == "" or bool(FOTO.fullmatch(valor))
        case _:
            raise ValueError(f"campo desconhecido: {campo}")


def checar_campo(campo: str, valor: str) -> str | None:
    """Devolve o motivo da rejeição sintática, ou None se o campo for válido."""
    if len(valor) > TAMANHO_MAXIMO[campo]:
        return f"tamanho acima de {TAMANHO_MAXIMO[campo]}"
    if CONTROLE.search(valor) or any(
        unicodedata.category(c) in CATEGORIAS_INVISIVEIS for c in valor
    ):
        return "caractere de controle"
    if not _formato_valido(campo, valor):
        return "formato inválido"
    return None


def validar_sintaxe(linha: int, registro: dict[str, str]) -> list[Rejeicao]:
    rejeicoes = []
    for campo, valor in registro.items():
        motivo = checar_campo(campo, valor)
        if motivo:
            valor_guardado = valor[:TAMANHO_VALOR_REJEICAO]
            rejeicoes.append(Rejeicao(linha, campo, valor_guardado, motivo))
    return rejeicoes


def converter(registro: dict[str, str]) -> Entrega:
    """Converte um registro que já passou pela validação sintática."""
    return Entrega(
        id=int(registro["id"]),
        data=date.fromisoformat(registro["data"]),
        placa=registro["placa"],
        motorista=registro["motorista"],
        origem=registro["origem"],
        destino=registro["destino"],
        nf=registro["nf"],
        peso_kg=Decimal(registro["peso_kg"]),
        valor_frete=Decimal(registro["valor_frete"]),
        status=registro["status"],
        foto_comprovante=registro["foto_comprovante"],
    )


def validar_semantica(linha: int, entrega: Entrega, hoje: date) -> list[Rejeicao]:
    regras = (
        ("peso_kg", entrega.peso_kg > 0, "deve ser maior que zero"),
        ("valor_frete", entrega.valor_frete > 0, "deve ser maior que zero"),
        ("data", entrega.data <= hoje, "data futura"),
        ("status", entrega.status in STATUS_PERMITIDOS, "status não permitido"),
    )
    return [
        Rejeicao(linha, campo, str(getattr(entrega, campo)), motivo)
        for campo, valido, motivo in regras
        if not valido
    ]


def validar_negocio(
    linha: int, entrega: Entrega, nfs_vistas: set[str]
) -> list[Rejeicao]:
    rejeicoes = []
    if entrega.nf in nfs_vistas:
        rejeicoes.append(Rejeicao(linha, "nf", entrega.nf, "NF duplicada no lote"))
    if entrega.status == "entregue" and not entrega.foto_comprovante:
        rejeicoes.append(
            Rejeicao(linha, "foto_comprovante", "", "foto obrigatória para entregue")
        )
    return rejeicoes


def validar_linha(
    linha: int, campos: list[str], hoje: date, nfs_vistas: set[str]
) -> tuple[Entrega | None, list[Rejeicao]]:
    """Aplica as três camadas em ordem e registra a NF da linha em nfs_vistas.

    Cada camada só roda se a anterior passou. A primeira ocorrência de uma NF no
    arquivo é a que vale; as seguintes são rejeitadas como duplicadas.
    """
    if len(campos) != len(COLUNAS):
        valor = ",".join(campos)[:TAMANHO_VALOR_REJEICAO]
        return None, [Rejeicao(linha, "linha", valor, MOTIVO_COLUNAS)]
    registro = dict(zip(COLUNAS, campos))
    rejeicoes = validar_sintaxe(linha, registro)
    if rejeicoes:
        return None, rejeicoes
    entrega = converter(registro)
    rejeicoes = validar_semantica(linha, entrega, hoje) or validar_negocio(
        linha, entrega, nfs_vistas
    )
    nfs_vistas.add(entrega.nf)
    return (None if rejeicoes else entrega), rejeicoes


def _falha_de_leitura(campos: list[str]) -> str | None:
    texto = "".join(campos)
    if "\x00" in texto:
        return "caractere NUL"
    if BYTE_INVALIDO.search(texto):
        return "byte inválido em UTF-8"
    return None


def _ocorrencias(resultado: ResultadoValidacao) -> int:
    return len(resultado.rejeicoes) + len(resultado.falhas)


def _registrar(resultado: ResultadoValidacao, rejeicoes: list[Rejeicao]) -> None:
    for rejeicao in rejeicoes:
        if _ocorrencias(resultado) < MAX_LINHAS_LOG:
            logger.warning(
                "linha %d rejeitada: campo %s, %s, valor %r",
                rejeicao.linha,
                rejeicao.campo,
                rejeicao.motivo,
                rejeicao.valor,
            )
        resultado.rejeicoes.append(rejeicao)


def _registrar_falha(
    resultado: ResultadoValidacao, linha: int, motivo: str, tipo: str = ""
) -> None:
    """tipo é o nome da classe da exceção inesperada; vai só para o log."""
    if _ocorrencias(resultado) < MAX_LINHAS_LOG:
        sufixo = f" ({tipo})" if tipo else ""
        logger.error("linha %d: falha técnica, %s%s", linha, motivo, sufixo)
    resultado.falhas.append(FalhaTecnica(linha, motivo))


def _resumir_excedente(resultado: ResultadoValidacao) -> None:
    if (excedente := _ocorrencias(resultado) - MAX_LINHAS_LOG) > 0:
        logger.warning(
            "%d ocorrência(s) sem linha própria no log: teto de %d",
            excedente,
            MAX_LINHAS_LOG,
        )


def _coluna_esperada(cabecalho: list[str]) -> str | None:
    """A primeira coluna do contrato que falta no lugar dela; None se só sobra."""
    for posicao, coluna in enumerate(COLUNAS):
        if cabecalho[posicao : posicao + 1] != [coluna]:
            return coluna
    return None


def _validar_linhas(
    leitor, hoje: date, max_registros: int | None = None
) -> ResultadoValidacao:
    try:
        cabecalho = next(leitor, None)
    except csv.Error as erro:
        raise ArquivoInvalido("cabeçalho malformado", linha=1) from erro
    if cabecalho:
        # Marca de início que o Excel e o Bloco de Notas põem no UTF-8.
        cabecalho[0] = cabecalho[0].removeprefix("\ufeff")
    if cabecalho is None or tuple(cabecalho) != COLUNAS:
        raise ArquivoInvalido(
            "cabeçalho diferente do contrato", 1, _coluna_esperada(cabecalho or [])
        )

    resultado = ResultadoValidacao()
    nfs_vistas: set[str] = set()
    registros = 0
    while True:
        malformada = False
        try:
            campos = next(leitor)
        except StopIteration:
            break
        except csv.Error:
            campos, malformada = [], True
        registros += malformada or bool(campos)
        if max_registros is not None and registros > max_registros:
            raise ArquivoInvalido(
                f"CSV acima de {max_registros} registros", leitor.line_num
            )
        if malformada:
            rejeicao = Rejeicao(leitor.line_num, "linha", "", MOTIVO_MALFORMADA)
            _registrar(resultado, [rejeicao])
            continue
        linha = leitor.line_num
        if not campos:
            continue
        if motivo := _falha_de_leitura(campos):
            _registrar_falha(resultado, linha, motivo)
            continue
        try:
            entrega, rejeicoes = validar_linha(linha, campos, hoje, nfs_vistas)
        except Exception as erro:  # noqa: BLE001 - nenhuma linha derruba o lote
            _registrar_falha(
                resultado, linha, MOTIVO_ERRO_INESPERADO, type(erro).__name__
            )
            continue
        if entrega is not None:
            resultado.validas.append(entrega)
        _registrar(resultado, rejeicoes)
    _resumir_excedente(resultado)
    return resultado


def _linhas_com_teto(
    arquivo: TextIO, max_caracteres: int, max_linhas: int, motivo: str
) -> Iterator[str]:
    """Entrega as linhas e levanta ArquivoInvalido(motivo) ao passar de um teto.

    O readline nunca lê mais que o que falta do teto, então nem uma linha sem
    fim carrega o arquivo inteiro na memória.
    """
    caracteres = linhas = 0
    while linha := arquivo.readline(max_caracteres - caracteres + 1):
        caracteres += len(linha)
        linhas += 1
        if caracteres > max_caracteres or linhas > max_linhas:
            raise ArquivoInvalido(motivo)
        yield linha


def validar_csv(caminho: Path, hoje: date | None = None) -> ResultadoValidacao:
    """Lê o CSV em streaming e separa válidas, rejeições e falhas técnicas.

    Levanta ArquivoInvalido quando o arquivo passa dos limites ou o cabeçalho
    não segue o contrato; qualquer problema numa linha fica só naquela linha.
    O primeiro passe mede linhas e caracteres; o segundo não aceita ler mais
    que isso, o que recusa um arquivo que cresceu entre os dois passes.
    """
    hoje = hoje or datetime.now(UTC).date()
    try:
        arquivo = abrir_arquivo_comum(
            caminho, MAX_BYTES_CSV, errors="surrogateescape", newline=""
        )
    except ArquivoRecusado as erro:
        raise ArquivoInvalido(f"CSV {erro.motivo}") from None
    except OSError as erro:
        raise ArquivoInvalido(f"CSV ilegível: {type(erro).__name__}") from None
    with arquivo:
        linhas = caracteres = 0
        for linha in _linhas_com_teto(
            arquivo,
            MAX_BYTES_CSV,
            MAX_LINHAS_CSV + 1,
            f"CSV acima de {MAX_BYTES_CSV} bytes ou de {MAX_LINHAS_CSV} linhas "
            "mais o cabeçalho durante a leitura",
        ):
            linhas += 1
            caracteres += len(linha)
        arquivo.seek(0)
        segundo_passe = _linhas_com_teto(
            arquivo, caracteres, linhas, "CSV mudou entre os dois passes da leitura"
        )
        return _validar_linhas(csv.reader(segundo_passe, strict=True), hoje)


def validar_conteudo(
    conteudo: bytes, hoje: date | None = None, max_registros: int = MAX_REGISTROS
) -> ResultadoValidacao:
    """As regras de validar_csv para um CSV que já está na memória.

    Quem chama limita os bytes antes; aqui o teto é de registros.
    """
    hoje = hoje or datetime.now(UTC).date()
    texto = io.TextIOWrapper(
        io.BytesIO(conteudo), encoding="utf-8", errors="surrogateescape", newline=""
    )
    return _validar_linhas(csv.reader(texto, strict=True), hoje, max_registros)

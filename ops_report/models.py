import re
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

STATUS_PERMITIDOS = ("entregue", "pendente", "devolvida")
TAMANHO_VALOR_REJEICAO = 200

# Identificador de cada execução: horário UTC e 8 dígitos hexadecimais
# aleatórios. Entra em nome de arquivo, banco e log, então todo ponto de uso
# confere com RUN_ID.fullmatch.
RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")


def novo_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"


def _escape(caractere: str) -> str:
    codigo = ord(caractere)
    return f"\\u{codigo:04x}" if codigo <= 0xFFFF else f"\\U{codigo:08x}"


def texto_visivel(texto: str) -> str:
    """Troca cada caractere não imprimível pelo escape \\uXXXX em texto comum.

    Controle, formatação (ex.: U+202E, que inverte a direção do texto), quebra
    de linha Unicode, uso privado e não atribuído viram texto inerte para o
    PDF, o banco, o painel e o MCP.
    """
    if texto.isprintable():
        return texto
    return "".join(c if c.isprintable() else _escape(c) for c in texto)


@dataclass(frozen=True)
class Entrega:
    id: int
    data: date
    placa: str
    motorista: str
    origem: str
    destino: str
    nf: str
    peso_kg: Decimal
    valor_frete: Decimal
    status: str
    foto_comprovante: str


@dataclass(frozen=True)
class Rejeicao:
    """O valor vem de fora: é guardado já neutralizado e com teto de tamanho."""

    linha: int
    campo: str
    valor: str
    motivo: str

    def __post_init__(self) -> None:
        valor = texto_visivel(self.valor[:TAMANHO_VALOR_REJEICAO])
        object.__setattr__(self, "valor", valor[:TAMANHO_VALOR_REJEICAO])

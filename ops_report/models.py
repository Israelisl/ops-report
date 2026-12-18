import re
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

STATUS_PERMITIDOS = ("entregue", "pendente", "devolvida")

# Identificador de cada execução: horário UTC e 8 dígitos hexadecimais
# aleatórios. Entra em nome de arquivo, banco e log, então todo ponto de uso
# confere com RUN_ID.fullmatch.
RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")


def novo_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"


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
    linha: int
    campo: str
    valor: str
    motivo: str

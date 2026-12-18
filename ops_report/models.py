from dataclasses import dataclass
from datetime import date
from decimal import Decimal

STATUS_PERMITIDOS = ("entregue", "pendente", "devolvida")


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

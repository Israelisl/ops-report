import re
import secrets
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

STATUS_PERMITIDOS = ("entregue", "pendente", "devolvida")
TAMANHO_VALOR_REJEICAO = 200
FORMATO_HORARIO_UTC = "%Y-%m-%dT%H:%M:%SZ"

STATUS_CONCLUIDO = "concluido"
STATUS_AVISOS = "concluido_com_avisos"
STATUS_REJEICOES = "concluido_com_rejeicoes"
STATUS_FALHA = "falha"
STATUS_EXECUCAO = (STATUS_CONCLUIDO, STATUS_AVISOS, STATUS_REJEICOES, STATUS_FALHA)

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


def status_da_execucao(falhou: bool, ocorrencias: int, avisos: Sequence[str]) -> str:
    """Falha técnica fatal vence rejeição, que vence aviso."""
    if falhou:
        return STATUS_FALHA
    if ocorrencias:
        return STATUS_REJEICOES
    return STATUS_AVISOS if avisos else STATUS_CONCLUIDO


@dataclass(frozen=True)
class Contagens:
    entregas: int = 0
    validas: int = 0
    rejeitadas: int = 0
    falhas_tecnicas: int = 0
    fotos_processadas: int = 0
    fotos_rejeitadas: int = 0

    @property
    def ocorrencias(self) -> int:
        """Linhas e fotos que não entraram no relatório."""
        return self.rejeitadas + self.falhas_tecnicas + self.fotos_rejeitadas


def _utc(horario: datetime) -> str:
    if horario.utcoffset() != timedelta(0):
        raise ValueError("horário do resumo precisa estar em UTC")
    return f"{horario:{FORMATO_HORARIO_UTC}}"


@dataclass(frozen=True)
class ResumoExecucao:
    """Só contagens, status, avisos de texto fixo e números do health check.

    Nenhum texto do CSV, do log ou das imagens entra aqui.
    """

    run_id: str
    inicio: datetime
    fim: datetime
    contagens: Contagens
    status: str
    avisos: tuple[str, ...] = ()
    health: dict | None = None

    def __post_init__(self) -> None:
        if not RUN_ID.fullmatch(self.run_id):
            raise ValueError("run_id fora do padrão")
        if self.status not in STATUS_EXECUCAO:
            raise ValueError("status desconhecido")
        _utc(self.inicio)
        _utc(self.fim)

    def para_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "inicio": _utc(self.inicio),
            "fim": _utc(self.fim),
            "contagens": asdict(self.contagens),
            "status": self.status,
            "avisos": list(self.avisos),
            "health": self.health,
        }

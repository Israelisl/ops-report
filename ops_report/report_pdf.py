import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ops_report.images import ResultadoImagens
from ops_report.models import Rejeicao
from ops_report.validation import ResultadoValidacao

# Limites para o PDF continuar legível e pequeno mesmo com o CSV no máximo.
MAX_REJEICOES_PDF = 500
MAX_MINIATURAS = 40
# O run_id entra no nome do arquivo: só caracteres que não mudam de pasta.
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class Totais:
    entregas: int
    validas: int
    rejeitadas: int
    falhas: int
    peso_total: Decimal
    frete_total: Decimal


@dataclass(frozen=True)
class DadosRelatorio:
    run_id: str
    data: date
    totais: Totais
    rejeicoes: list[Rejeicao]
    rejeicoes_omitidas: int
    resumo_log: dict
    miniaturas: list[tuple[str, Path]]
    miniaturas_omitidas: int
    fotos_recusadas: int


def preparar_dados(
    run_id: str,
    data: date,
    validacao: ResultadoValidacao,
    resumo_log: dict,
    imagens: ResultadoImagens,
) -> DadosRelatorio:
    """Junta o que o relatório mostra, sem nada de ReportLab."""
    totais = Totais(
        entregas=len(validacao.validas)
        + validacao.linhas_rejeitadas
        + len(validacao.falhas),
        validas=len(validacao.validas),
        rejeitadas=validacao.linhas_rejeitadas,
        falhas=len(validacao.falhas),
        peso_total=sum((e.peso_kg for e in validacao.validas), Decimal("0")),
        frete_total=sum((e.valor_frete for e in validacao.validas), Decimal("0")),
    )
    miniaturas = [(p.nome, p.miniatura) for p in imagens.processadas]
    return DadosRelatorio(
        run_id=run_id,
        data=data,
        totais=totais,
        rejeicoes=validacao.rejeicoes[:MAX_REJEICOES_PDF],
        rejeicoes_omitidas=max(0, len(validacao.rejeicoes) - MAX_REJEICOES_PDF),
        resumo_log=resumo_log,
        miniaturas=miniaturas[:MAX_MINIATURAS],
        miniaturas_omitidas=max(0, len(miniaturas) - MAX_MINIATURAS),
        fotos_recusadas=len(imagens.rejeicoes),
    )


def nome_arquivo(run_id: str, data: date) -> str:
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("run_id inválido para nome de arquivo")
    return f"relatorio-{data:%Y-%m-%d}-{run_id}.pdf"

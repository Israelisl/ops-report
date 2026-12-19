"""python -m ops_report.web.demo: histórico de demonstração em data/demo.db.

Sempre o mesmo conteúdo, montado pelo gerador e pela validação do projeto. O
caminho é fixo: o comando apaga o que havia no banco, então não aceita um
--banco que pudesse apontar para o histórico de verdade.
"""

import argparse
import contextlib
import hashlib
import sqlite3
import sys
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta

from ops_report.arquivos import ArquivoRecusado
from ops_report.config import BANCO_DEMO
from ops_report.generator import DATA_BASE, criar_lote, criar_maliciosas
from ops_report.models import (
    FORMATO_HORARIO_UTC,
    Contagens,
    Entrega,
    Rejeicao,
    status_da_execucao,
)
from ops_report.validation import validar_linha
from ops_report.web import db
from ops_report.web.relatorio import validar_relatorio

QTD_EXECUCOES = 72
# Proporção de linhas com erro, em ciclo; o zero dá execuções sem rejeição.
PROPORCOES = (0.04, 0.06, 0.0, 0.05, 0.08, 0.03, 0.0)
# Uma semana ruim, para o gráfico e a variação terem o que mostrar.
SEMANA_RUIM = range(50, 57)
PROPORCAO_RUIM = 0.22
EXECUCOES_COM_FALHA = frozenset({11, 38, 59})
EXECUCOES_COM_AVISO = frozenset({2, 16, 27, 44, 65})
AVISO = "e-mail não enviado"


def _validar(
    entregas: list[Entrega], hoje: date
) -> tuple[list[Entrega], list[Rejeicao]]:
    """As mesmas regras da CLI, linha a linha; a 1 do arquivo é o cabeçalho."""
    validas, rejeicoes = [], []
    nfs_vistas: set[str] = set()
    for linha, entrega in enumerate(entregas, 2):
        campos = [str(valor) for valor in asdict(entrega).values()]
        valida, recusas = validar_linha(linha, campos, hoje, nfs_vistas)
        if valida is not None:
            validas.append(valida)
        rejeicoes += recusas
    return validas, rejeicoes


def _relatorio(
    numero: int, dia: date, entregas: list[Entrega], falhou: bool, avisos: list[str]
) -> dict:
    inicio = datetime.combine(dia, time(9, 0, numero % 60), UTC)
    fim = inicio + timedelta(seconds=20 + numero % 25)
    validas, rejeicoes = _validar(entregas, dia)
    rejeitadas = len({r.linha for r in rejeicoes})
    contagens = Contagens(
        entregas=len(entregas),
        validas=len(validas),
        rejeitadas=rejeitadas,
        fotos_processadas=len(
            {e.foto_comprovante for e in validas if e.foto_comprovante}
        ),
    )
    sufixo = hashlib.sha256(f"demo-{numero}".encode()).hexdigest()[:8]
    # A validação da API é a mesma do POST: a demonstração não abre atalho.
    return validar_relatorio(
        {
            "run_id": f"{inicio:%Y%m%dT%H%M%SZ}-{sufixo}",
            "arquivo": f"entregas-{dia:%Y-%m-%d}.csv",
            "inicio": f"{inicio:{FORMATO_HORARIO_UTC}}",
            "fim": f"{fim:{FORMATO_HORARIO_UTC}}",
            "status": status_da_execucao(falhou, rejeitadas, avisos),
            "contagens": asdict(contagens),
            "avisos": avisos,
            "health": None,
            "rejeicoes": [asdict(r) for r in rejeicoes],
        }
    )


def criar_historico(hostil: bool = False) -> list[dict]:
    """Uma execução por dia até DATA_BASE; com hostil, mais uma com os ataques."""
    primeiro = DATA_BASE - timedelta(days=QTD_EXECUCOES - 1)
    relatorios = []
    for numero in range(QTD_EXECUCOES):
        dia = primeiro + timedelta(days=numero)
        falhou = numero in EXECUCOES_COM_FALHA
        proporcao = PROPORCOES[numero % len(PROPORCOES)]
        if numero in SEMANA_RUIM:
            proporcao = PROPORCAO_RUIM
        # Falha fatal acontece antes de ler o CSV: nenhuma linha contada.
        quantidade = 0 if falhou else 90 + numero * 37 % 70
        entregas = criar_lote(numero, dia, quantidade, proporcao) if quantidade else []
        avisos = [AVISO] if numero in EXECUCOES_COM_AVISO else []
        relatorios.append(_relatorio(numero, dia, entregas, falhou, avisos))
    if hostil:
        dia = DATA_BASE + timedelta(days=1)
        relatorios.append(
            _relatorio(QTD_EXECUCOES, dia, criar_maliciosas(1), False, [])
        )
    return relatorios


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ops_report.web.demo",
        description=f"Recria o histórico de demonstração em {BANCO_DEMO}.",
    )
    parser.add_argument(
        "--hostil",
        action="store_true",
        help="acrescenta uma execução com ataques simulados, para testar as defesas",
    )
    args = parser.parse_args(argv)
    relatorios = criar_historico(args.hostil)
    try:
        db.preparar_banco(BANCO_DEMO)
        with contextlib.closing(db.conectar(BANCO_DEMO)) as conexao:
            db.substituir_historico(conexao, relatorios)
    except ArquivoRecusado as erro:
        print(f"banco recusado: {erro}", file=sys.stderr)
        return 1
    except db.BancoInvalido:
        print("banco recusado: schema mais novo que o código", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as erro:
        print(f"demonstração não gerada: {type(erro).__name__}", file=sys.stderr)
        return 1
    print(f"{len(relatorios)} execuções gravadas em {BANCO_DEMO}")
    print(f"Painel: python -m ops_report.web --banco {BANCO_DEMO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

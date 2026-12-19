"""Conteúdo da página Assistente: o que o servidor MCP oferece e exemplos.

Os textos das tools ficam escritos aqui, e não lidos do servidor: importar mcp_server no painel dobraria
a memória dele. tests/test_web_assistente.py compara nomes e parâmetros com o
servidor real. Os exemplos usam as mesmas consultas de db que as tools.
"""

import json
import sqlite3

from ops_report.validation import COLUNAS
from ops_report.web import db

TOOLS = (
    {
        "nome": "listar_execucoes",
        "descricao": "As execuções mais recentes primeiro, com status e contagens.",
        "parametros": (("limite", "de 1 a 50; sem ele, 10"),),
    },
    {
        "nome": "detalhe_execucao",
        "descricao": "Uma execução, com as rejeições agrupadas por campo e motivo.",
        "parametros": (("run_id", "obrigatório; o código da execução"),),
    },
    {
        "nome": "listar_rejeicoes",
        "descricao": "As rejeições de uma execução, por linha do CSV.",
        "parametros": (
            ("run_id", "obrigatório; o código da execução"),
            ("campo", "opcional; só as rejeições desse campo"),
            ("limite", "de 1 a 50; sem ele, 10"),
        ),
    },
)
RECURSO = "ops-report://ultima-execucao"
PROMPT = "resumo_diario"
# Caminho de exemplo, nunca o desta máquina: a página não revela a pasta real.
PASTA_EXEMPLO = "/caminho/do/ops-report"
CONFIGURACAO = json.dumps(
    {
        "mcpServers": {
            "ops-report": {
                "type": "stdio",
                "command": f"{PASTA_EXEMPLO}/.venv/bin/python",
                "args": ["-m", "ops_report.mcp_server"],
                "cwd": PASTA_EXEMPLO,
            }
        }
    },
    indent=2,
)
# Tetos dos exemplos, dentro do limite de 1 a 50 das tools.
EXECUCOES_NO_EXEMPLO = 3
ITENS_NO_EXEMPLO = 5
# Os campos que listar_rejeicoes aceita; outro valor gravado não vira exemplo.
CAMPOS = (*COLUNAS, "linha")


def consultas(conexao: sqlite3.Connection) -> dict | None:
    """Resultado das três perguntas de exemplo; None com o histórico vazio."""
    execucoes = db.listar_execucoes(conexao, EXECUCOES_NO_EXEMPLO, 0)
    if not execucoes:
        return None
    run_id = execucoes[0]["run_id"]
    grupos = db.agrupar_rejeicoes(conexao, run_id, ITENS_NO_EXEMPLO)["grupos"]
    campo = next((g["campo"] for g in grupos if g["campo"] in CAMPOS), None)
    rejeicoes = []
    if campo is not None:
        detalhe = db.buscar_execucao(conexao, run_id, ITENS_NO_EXEMPLO, 0, campo)
        rejeicoes = detalhe["rejeicoes"] if detalhe else []
    return {
        "limite": EXECUCOES_NO_EXEMPLO,
        "itens": ITENS_NO_EXEMPLO,
        "run_id": run_id,
        "execucoes": execucoes,
        "grupos": grupos,
        "campo": campo,
        "rejeicoes": rejeicoes,
    }

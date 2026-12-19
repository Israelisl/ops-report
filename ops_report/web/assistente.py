"""Textos da página Assistente: o que o servidor MCP oferece.

Escritos aqui, e não lidos do servidor: importar mcp_server no painel dobraria
a memória dele. tests/test_web_assistente.py compara nomes e parâmetros com o
servidor real.
"""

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

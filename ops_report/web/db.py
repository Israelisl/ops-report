"""Histórico das execuções no SQLite: tabelas runs e rejections.

Todo valor entra por parâmetro (?): o texto do SQL é sempre constante, então
um valor como "x'); DROP TABLE runs; --" é gravado como texto comum.
"""

import contextlib
import json
import math
import sqlite3
from pathlib import Path

from ops_report.arquivos import MODO_DATA, abrir_pasta, preparar_arquivo_privado
from ops_report.models import exibir_arquivo

VERSAO_SCHEMA = 3
BUSY_TIMEOUT_MS = 5000
# Envio pelo painel: quem espera é uma pessoa, e cada espera segura uma thread.
BUSY_TIMEOUT_ENVIO_MS = 1000
# Teto do histórico para o envio pelo painel, contando toda execução gravada.
MAX_EXECUCOES_ENVIO = 200
MAX_LIMITE = 100
# Grupos (campo, motivo) mostrados no detalhe; os totais contam todos.
MAX_GRUPOS = 50
# Tetos do JSON lido do banco: cabem os 50 avisos de 200 caracteres que a API
# aceita, mesmo com todo caractere escapado, e o health, que tem 2 níveis.
MAX_JSON = 128 * 1024
MAX_PROFUNDIDADE_JSON = 4
AVISOS_ILEGIVEIS = "avisos ilegíveis no histórico"
HEALTH_ILEGIVEL = "health ilegível no histórico"
CONTAGENS = (
    "entregas",
    "validas",
    "rejeitadas",
    "falhas_tecnicas",
    "fotos_processadas",
    "fotos_rejeitadas",
)

CAMPOS_HEALTH = {
    "estado",
    "cpu",
    "memoria",
    "disco_livre",
    "alertas",
    "falha",
    "alerta_nao_enviado",
}

# Versão -> script que leva o banco da versão anterior até ela, numa transação.
MIGRACOES = {
    1: """
BEGIN;
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    inicio TEXT NOT NULL,
    fim TEXT NOT NULL,
    status TEXT NOT NULL,
    entregas INTEGER NOT NULL,
    validas INTEGER NOT NULL,
    rejeitadas INTEGER NOT NULL,
    falhas_tecnicas INTEGER NOT NULL,
    fotos_processadas INTEGER NOT NULL,
    fotos_rejeitadas INTEGER NOT NULL,
    avisos TEXT NOT NULL,
    health TEXT,
    recebido_em TEXT NOT NULL
);
CREATE TABLE rejections (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    linha INTEGER NOT NULL,
    campo TEXT NOT NULL,
    valor TEXT NOT NULL,
    motivo TEXT NOT NULL
);
CREATE INDEX idx_rejections_run_id ON rejections (run_id);
PRAGMA user_version = 1;
COMMIT;
""",
    # Execução gravada antes desta versão fica sem nome de arquivo (NULL).
    2: """
BEGIN;
ALTER TABLE runs ADD COLUMN arquivo TEXT;
PRAGMA user_version = 2;
COMMIT;
""",
    # Só o envio pelo painel grava o hash; NULL não conta como repetido.
    3: """
BEGIN;
ALTER TABLE runs ADD COLUMN hash_conteudo TEXT;
CREATE UNIQUE INDEX idx_runs_hash_conteudo ON runs (hash_conteudo);
PRAGMA user_version = 3;
COMMIT;
""",
}

SQL_INSERIR_RUN = """
INSERT INTO runs (
    run_id, inicio, fim, status, entregas, validas, rejeitadas,
    falhas_tecnicas, fotos_processadas, fotos_rejeitadas, avisos, health,
    recebido_em, arquivo, hash_conteudo
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
SQL_INSERIR_REJEICAO = """
INSERT INTO rejections (run_id, linha, campo, valor, motivo) VALUES (?, ?, ?, ?, ?)
"""
SQL_LISTAR = """
SELECT runs.*, (
    SELECT COUNT(*) FROM rejections WHERE rejections.run_id = runs.run_id
) AS rejeicoes_registradas
FROM runs ORDER BY runs.id DESC LIMIT ? OFFSET ?
"""
SQL_LISTAR_POR_STATUS = """
SELECT runs.*, (
    SELECT COUNT(*) FROM rejections WHERE rejections.run_id = runs.run_id
) AS rejeicoes_registradas
FROM runs WHERE runs.status = ? ORDER BY runs.id DESC LIMIT ? OFFSET ?
"""
SQL_RESUMO = """
SELECT COUNT(*) AS total,
    (SELECT inicio FROM runs ORDER BY id DESC LIMIT 1) AS ultima
FROM runs
"""
# As últimas execuções, da mais antiga para a mais recente, só com o que o
# gráfico e a variação usam.
SQL_RECENTES = """
SELECT run_id, arquivo, inicio, status, entregas, rejeitadas, falhas_tecnicas
FROM (SELECT * FROM runs ORDER BY id DESC LIMIT ?) ORDER BY id
"""
SQL_POR_STATUS = "SELECT status, COUNT(*) AS total FROM runs GROUP BY status"
# Uma consulta só: a execução vem repetida em cada linha de rejeição, e o
# total sai da janela, contado antes do LIMIT. Sem rejeição, o LEFT JOIN
# devolve uma linha com as colunas de rejeição nulas.
SQL_DETALHE = """
SELECT runs.*, COUNT(rejections.id) OVER () AS rejeicoes_registradas,
    rejections.linha, rejections.campo, rejections.valor, rejections.motivo
FROM runs LEFT JOIN rejections ON rejections.run_id = runs.run_id
WHERE runs.run_id = ?
ORDER BY rejections.linha, rejections.id
LIMIT ? OFFSET ?
"""
# Igual à de cima, com o filtro no ON: sem rejeição do campo, a execução
# ainda vem, com as colunas de rejeição nulas.
SQL_DETALHE_POR_CAMPO = """
SELECT runs.*, COUNT(rejections.id) OVER () AS rejeicoes_registradas,
    rejections.linha, rejections.campo, rejections.valor, rejections.motivo
FROM runs LEFT JOIN rejections
    ON rejections.run_id = runs.run_id AND rejections.campo = ?
WHERE runs.run_id = ?
ORDER BY rejections.linha, rejections.id
LIMIT ? OFFSET ?
"""
# O mesmo, para um grupo só: o par (campo, motivo) de SQL_GRUPOS.
SQL_DETALHE_POR_GRUPO = """
SELECT runs.*, COUNT(rejections.id) OVER () AS rejeicoes_registradas,
    rejections.linha, rejections.campo, rejections.valor, rejections.motivo
FROM runs LEFT JOIN rejections
    ON rejections.run_id = runs.run_id
    AND rejections.campo = ? AND rejections.motivo = ?
WHERE runs.run_id = ?
ORDER BY rejections.linha, rejections.id
LIMIT ? OFFSET ?
"""
# As janelas rodam depois do GROUP BY e antes do LIMIT: contam todos os grupos.
SQL_GRUPOS = """
SELECT campo, motivo, COUNT(*) AS total,
    COUNT(*) OVER () AS grupos,
    SUM(COUNT(*)) OVER () AS rejeicoes
FROM rejections WHERE run_id = ?
GROUP BY campo, motivo
ORDER BY total DESC, campo, motivo
LIMIT ?
"""
# Os seis pares (campo, motivo) mais comuns das últimas execuções, as mesmas de
# SQL_RECENTES. Não lê linha nem valor.
SQL_MOTIVOS = """
SELECT campo, motivo, COUNT(*) AS total
FROM rejections
WHERE run_id IN (SELECT run_id FROM runs ORDER BY id DESC LIMIT ?)
GROUP BY campo, motivo
ORDER BY total DESC, campo, motivo
LIMIT 6
"""


# O que a conexão de leitura pode fazer. Lista do permitido, não do proibido:
# ação nova do SQLite, tabela ou função fora daqui já nasce recusada.
TABELAS_DO_HISTORICO = frozenset({"runs", "rejections"})
FUNCOES_DE_LEITURA = frozenset({"count", "sum"})
# A lista do painel só conta e agrupa rejeições: não lê linha nem valor.
COLUNAS_DE_REJEICAO_NA_LISTA = frozenset({"run_id", "campo", "motivo"})


class BancoInvalido(Exception):
    """Banco com schema mais novo que este código."""


class RunIdRepetido(Exception):
    """Já existe execução gravada com este run_id."""


class ConteudoRepetido(Exception):
    """Este conteúdo já foi enviado; run_id é o da execução original."""

    def __init__(self, run_id: str) -> None:
        super().__init__("conteúdo já enviado")
        self.run_id = run_id


class HistoricoCheio(Exception):
    """O histórico chegou a MAX_EXECUCOES_ENVIO."""


def banco_ocupado(erro: sqlite3.Error) -> bool:
    """Outra conexão segurou o banco além do busy_timeout."""
    # O byte baixo é o código principal; o resto detalha a variante.
    codigo = getattr(erro, "sqlite_errorcode", 0) & 0xFF
    return codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def conectar(caminho: Path, espera_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """Abre o banco existente (mode=rw: nunca cria um arquivo novo pelo caminho).

    autocommit=True deixa as transações explícitas (BEGIN/COMMIT) em quem grava.
    O timeout do connect é o busy_timeout da conexão.
    """
    uri = f"{caminho.absolute().as_uri()}?mode=rw"
    conexao = sqlite3.connect(uri, uri=True, timeout=espera_ms / 1000, autocommit=True)
    try:
        conexao.execute("PRAGMA foreign_keys = ON")
        conexao.execute("PRAGMA journal_mode = WAL")
    except BaseException:
        conexao.close()
        raise
    conexao.row_factory = sqlite3.Row
    return conexao


def _autorizar_leitura(
    acao: int, arg1: str | None, arg2: str | None, _banco, _gatilho
) -> int:
    """Só SELECT nas tabelas do histórico, com as funções que as consultas usam."""
    permitido = (
        acao == sqlite3.SQLITE_SELECT
        or (acao == sqlite3.SQLITE_READ and arg1 in TABELAS_DO_HISTORICO)
        or (acao == sqlite3.SQLITE_FUNCTION and str(arg2).lower() in FUNCOES_DE_LEITURA)
    )
    return sqlite3.SQLITE_OK if permitido else sqlite3.SQLITE_DENY


def _autorizar_lista(
    acao: int, arg1: str | None, arg2: str | None, banco, gatilho
) -> int:
    """O que a leitura pode, menos as outras colunas de rejections, mais o BEGIN.

    O SQLite não diz aqui o tipo do BEGIN; com mode=ro, nenhum deles grava.
    """
    if acao == sqlite3.SQLITE_TRANSACTION and arg1 == "BEGIN":
        return sqlite3.SQLITE_OK
    if (
        acao == sqlite3.SQLITE_READ
        and arg1 == "rejections"
        and arg2 not in COLUNAS_DE_REJEICAO_NA_LISTA
    ):
        return sqlite3.SQLITE_DENY
    return _autorizar_leitura(acao, arg1, arg2, banco, gatilho)


def _autorizar_gravacao(
    acao: int, arg1: str | None, arg2: str | None, banco, gatilho
) -> int:
    """O que a leitura pode, mais inserir no histórico dentro de uma transação."""
    if acao == sqlite3.SQLITE_TRANSACTION:
        return sqlite3.SQLITE_OK
    if acao == sqlite3.SQLITE_INSERT and arg1 in TABELAS_DO_HISTORICO:
        return sqlite3.SQLITE_OK
    return _autorizar_leitura(acao, arg1, arg2, banco, gatilho)


def conectar_gravacao(
    caminho: Path, espera_ms: int = BUSY_TIMEOUT_MS
) -> sqlite3.Connection:
    """A conexão dos dois POST: só acrescenta execuções, nunca altera nem apaga.

    conectar() continua sem autorizador para a migração e a demonstração, que
    criam tabelas e apagam linhas.
    """
    conexao = conectar(caminho, espera_ms)
    conexao.set_authorizer(_autorizar_gravacao)
    return conexao


def conectar_leitura(caminho: Path) -> sqlite3.Connection:
    """Abre o banco existente só para leitura, em três camadas.

    mode=ro faz o SQLite recusar escrita no arquivo; query_only recusa
    qualquer comando que grave, mesmo que a primeira camada falhe. Nenhuma das
    duas impede ATTACH, que abre outro arquivo, nem um PRAGMA que desligue o
    query_only: isso fica com o autorizador, ligado por último porque também
    recusaria os PRAGMAs da abertura.
    """
    uri = f"{caminho.absolute().as_uri()}?mode=ro"
    conexao = sqlite3.connect(
        uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000, autocommit=True
    )
    try:
        conexao.execute("PRAGMA busy_timeout = 5000")
        conexao.execute("PRAGMA query_only = ON")
    except BaseException:
        conexao.close()
        raise
    conexao.row_factory = sqlite3.Row
    conexao.set_authorizer(_autorizar_leitura)
    return conexao


def conectar_lista(caminho: Path) -> sqlite3.Connection:
    """conectar_leitura com o autorizador da lista do painel, já em transação.

    Todas as consultas veem o banco como estava na primeira. Fechar a conexão
    encerra a transação.
    """
    conexao = conectar_leitura(caminho)
    try:
        conexao.set_authorizer(_autorizar_lista)
        conexao.execute("BEGIN")
    except BaseException:
        conexao.close()
        raise
    return conexao


def _desfazer(conexao: sqlite3.Connection) -> None:
    if conexao.in_transaction:
        conexao.execute("ROLLBACK")


def migrar(conexao: sqlite3.Connection) -> None:
    versao = conexao.execute("PRAGMA user_version").fetchone()[0]
    if versao > VERSAO_SCHEMA:
        raise BancoInvalido("schema do banco mais novo que o código")
    for proxima in range(versao + 1, VERSAO_SCHEMA + 1):
        try:
            conexao.executescript(MIGRACOES[proxima])
        except BaseException:
            _desfazer(conexao)
            raise


def preparar_banco(caminho: Path) -> None:
    """Na partida: pasta privada (0700), banco em 0600 e schema na versão atual.

    O SQLite copia o modo do banco para os arquivos -wal e -shm.
    """
    with abrir_pasta(caminho.parent, criar=True, modo=MODO_DATA, privada=True) as pasta:
        preparar_arquivo_privado(pasta, caminho.name)
    with contextlib.closing(conectar(caminho)) as conexao:
        migrar(conexao)


def _inserir(
    conexao: sqlite3.Connection,
    relatorio: dict,
    recebido_em: str,
    hash_conteudo: str | None = None,
) -> None:
    """Insere a execução e as rejeições; a transação é de quem chama."""
    contagens = relatorio["contagens"]
    health = relatorio["health"]
    linha_run = (
        relatorio["run_id"],
        relatorio["inicio"],
        relatorio["fim"],
        relatorio["status"],
        *(contagens[nome] for nome in CONTAGENS),
        json.dumps(relatorio["avisos"]),
        None if health is None else json.dumps(health),
        recebido_em,
        relatorio["arquivo"],
        hash_conteudo,
    )
    linhas_rejeicao = [
        (relatorio["run_id"], r["linha"], r["campo"], r["valor"], r["motivo"])
        for r in relatorio["rejeicoes"]
    ]
    conexao.execute(SQL_INSERIR_RUN, linha_run)
    conexao.executemany(SQL_INSERIR_REJEICAO, linhas_rejeicao)


def gravar_relatorio(
    conexao: sqlite3.Connection, relatorio: dict, recebido_em: str
) -> None:
    """Grava a execução e as rejeições numa transação: tudo ou nada.

    O relatório já foi validado (web/relatorio.py). BEGIN IMMEDIATE reserva a
    escrita antes da checagem do run_id, então duas gravações simultâneas do
    mesmo relatório não passam as duas pela checagem.
    """
    conexao.execute("BEGIN IMMEDIATE")
    try:
        existe = conexao.execute(
            "SELECT 1 FROM runs WHERE run_id = ?", (relatorio["run_id"],)
        ).fetchone()
        if existe:
            raise RunIdRepetido("run_id já registrado")
        _inserir(conexao, relatorio, recebido_em)
        conexao.execute("COMMIT")
    except BaseException:
        _desfazer(conexao)
        raise


def gravar_envio(
    conexao: sqlite3.Connection, relatorio: dict, recebido_em: str, hash_conteudo: str
) -> None:
    """Grava a execução enviada pelo painel, sem repetir nem passar do teto.

    BEGIN IMMEDIATE reserva a escrita antes das duas consultas: nenhuma outra
    gravação entra entre a contagem e o INSERT. O índice único do hash é a
    última barreira, e vale até para um processo que não passe por aqui.
    """
    conexao.execute("BEGIN IMMEDIATE")
    try:
        original = conexao.execute(
            "SELECT run_id FROM runs WHERE hash_conteudo = ?", (hash_conteudo,)
        ).fetchone()
        if original:
            raise ConteudoRepetido(original["run_id"])
        total = conexao.execute("SELECT COUNT(*) AS total FROM runs").fetchone()
        if total["total"] >= MAX_EXECUCOES_ENVIO:
            raise HistoricoCheio("histórico no teto de execuções")
        _inserir(conexao, relatorio, recebido_em, hash_conteudo)
        conexao.execute("COMMIT")
    except BaseException:
        _desfazer(conexao)
        raise


def substituir_historico(conexao: sqlite3.Connection, relatorios: list[dict]) -> None:
    """Troca todo o conteúdo do banco numa transação; erro mantém o anterior.

    Só o histórico de demonstração usa (web/demo.py), no banco próprio dele.
    """
    conexao.execute("BEGIN IMMEDIATE")
    try:
        conexao.execute("DELETE FROM rejections")
        conexao.execute("DELETE FROM runs")
        for relatorio in relatorios:
            _inserir(conexao, relatorio, relatorio["fim"])
        conexao.execute("COMMIT")
    except BaseException:
        _desfazer(conexao)
        raise


def _dentro_do_teto(valor: object, niveis: int) -> bool:
    if isinstance(valor, float):
        return math.isfinite(valor)
    if not isinstance(valor, (list, dict)):
        return True
    itens = valor.values() if isinstance(valor, dict) else valor
    return niveis > 0 and all(_dentro_do_teto(item, niveis - 1) for item in itens)


def _ler_json(texto: object) -> object:
    """JSON de uma coluna, ou None se ilegível ou acima dos tetos."""
    if not isinstance(texto, str) or len(texto) > MAX_JSON:
        return None
    try:
        valor = json.loads(texto)
    except (ValueError, RecursionError):
        return None
    return valor if _dentro_do_teto(valor, MAX_PROFUNDIDADE_JSON) else None


def _execucao(linha: sqlite3.Row) -> dict:
    """Texto lido do banco é dado não confiável: sai só como valor de JSON.

    Coluna ilegível vira aviso fixo na própria execução, sem derrubar a lista.
    """
    avisos = _ler_json(linha["avisos"])
    if not isinstance(avisos, list) or not all(isinstance(a, str) for a in avisos):
        avisos = [AVISOS_ILEGIVEIS]
    health = None
    if linha["health"] is not None:
        health = _ler_json(linha["health"])
        if not isinstance(health, dict) or set(health) != CAMPOS_HEALTH:
            health = None
            avisos.append(HEALTH_ILEGIVEL)
    # Só a partida da API migra o banco: o MCP pode abrir um ainda sem a coluna.
    arquivo = linha["arquivo"] if "arquivo" in linha.keys() else None
    return {
        "run_id": linha["run_id"],
        "arquivo": exibir_arquivo(arquivo),
        "inicio": linha["inicio"],
        "fim": linha["fim"],
        "status": linha["status"],
        "contagens": {nome: linha[nome] for nome in CONTAGENS},
        "avisos": avisos,
        "health": health,
        "rejeicoes_registradas": linha["rejeicoes_registradas"],
        "recebido_em": linha["recebido_em"],
    }


def listar_execucoes(
    conexao: sqlite3.Connection,
    limite: int,
    deslocamento: int,
    status: str | None = None,
) -> list[dict]:
    """Mais recente primeiro; o limite é cortado em MAX_LIMITE.

    Com status, só as execuções gravadas com ele; quem chama valida o valor.
    """
    limite = max(0, min(limite, MAX_LIMITE))
    deslocamento = max(0, deslocamento)
    if status is None:
        linhas = conexao.execute(SQL_LISTAR, (limite, deslocamento))
    else:
        linhas = conexao.execute(SQL_LISTAR_POR_STATUS, (status, limite, deslocamento))
    return [_execucao(linha) for linha in linhas]


def inteiro_lido(valor: object) -> int:
    """Contagem lida do banco: fora de inteiro não negativo, vira zero."""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    if isinstance(valor, int) and not isinstance(valor, bool) and valor > 0:
        return valor
    return 0


def resumir_execucoes(conexao: sqlite3.Connection) -> dict:
    """Total de execuções e início da última gravada."""
    linha = conexao.execute(SQL_RESUMO).fetchone()
    return {
        "total": inteiro_lido(linha["total"]),
        "ultima": linha["ultima"],
    }


def execucoes_recentes(conexao: sqlite3.Connection, limite: int) -> list[dict]:
    """As últimas execuções em ordem cronológica, com as contagens já conferidas."""
    limite = max(0, min(limite, MAX_LIMITE))
    return [
        {
            "run_id": linha["run_id"],
            "arquivo": exibir_arquivo(linha["arquivo"]),
            "inicio": linha["inicio"],
            "status": linha["status"],
            "entregas": inteiro_lido(linha["entregas"]),
            "problemas": inteiro_lido(linha["rejeitadas"])
            + inteiro_lido(linha["falhas_tecnicas"]),
        }
        for linha in conexao.execute(SQL_RECENTES, (limite,))
    ]


def contar_por_status(conexao: sqlite3.Connection) -> dict[str, int]:
    """Quantas execuções há de cada status gravado, numa consulta só."""
    return {
        linha["status"]: inteiro_lido(linha["total"])
        for linha in conexao.execute(SQL_POR_STATUS)
    }


def agrupar_rejeicoes(conexao: sqlite3.Connection, run_id: str, limite: int) -> dict:
    """Rejeições da execução por (campo, motivo), mais frequentes primeiro.

    Vêm no máximo MAX_GRUPOS grupos; total_grupos e total_rejeicoes contam
    todos, para quem mostra saber quanto ficou de fora.
    """
    limite = max(1, min(limite, MAX_GRUPOS))
    linhas = conexao.execute(SQL_GRUPOS, (run_id, limite)).fetchall()
    if not linhas:
        return {"grupos": [], "total_grupos": 0, "total_rejeicoes": 0}
    return {
        "grupos": [
            {
                "campo": linha["campo"],
                "motivo": linha["motivo"],
                "total": inteiro_lido(linha["total"]),
            }
            for linha in linhas
        ],
        "total_grupos": inteiro_lido(linhas[0]["grupos"]),
        "total_rejeicoes": inteiro_lido(linhas[0]["rejeicoes"]),
    }


def motivos_frequentes(conexao: sqlite3.Connection, execucoes: int) -> list[dict]:
    """Os seis pares (campo, motivo) mais comuns nas últimas execuções."""
    execucoes = max(0, min(execucoes, MAX_LIMITE))
    return [
        {
            "campo": linha["campo"],
            "motivo": linha["motivo"],
            "total": inteiro_lido(linha["total"]),
        }
        for linha in conexao.execute(SQL_MOTIVOS, (execucoes,))
    ]


def buscar_execucao(
    conexao: sqlite3.Connection,
    run_id: str,
    limite: int,
    deslocamento: int,
    campo: str | None = None,
    motivo: str | None = None,
) -> dict | None:
    """Execução com uma página de rejeições, por linha do CSV; None se não há.

    Com campo, só as rejeições dele; com campo e motivo, só as do par. Quem
    chama valida os valores. Página além do fim também dá None: quem chama
    responde 404 nos dois casos.
    """
    limite = max(1, min(limite, MAX_LIMITE))
    deslocamento = max(0, deslocamento)
    if campo is None:
        linhas = conexao.execute(SQL_DETALHE, (run_id, limite, deslocamento))
    elif motivo is None:
        linhas = conexao.execute(
            SQL_DETALHE_POR_CAMPO, (campo, run_id, limite, deslocamento)
        )
    else:
        linhas = conexao.execute(
            SQL_DETALHE_POR_GRUPO, (campo, motivo, run_id, limite, deslocamento)
        )
    linhas = linhas.fetchall()
    if not linhas:
        return None
    execucao = _execucao(linhas[0])
    execucao["rejeicoes"] = [
        {nome: linha[nome] for nome in ("linha", "campo", "valor", "motivo")}
        for linha in linhas
        if linha["linha"] is not None
    ]
    return execucao

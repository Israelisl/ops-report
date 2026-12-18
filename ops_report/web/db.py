"""Histórico das execuções no SQLite: tabelas runs e rejections.

Todo valor entra por parâmetro (?): o texto do SQL é sempre constante, então
um valor como "x'); DROP TABLE runs; --" é gravado como texto comum.
"""

import contextlib
import json
import sqlite3
from pathlib import Path

from ops_report.arquivos import MODO_DATA, abrir_pasta, preparar_arquivo_privado

VERSAO_SCHEMA = 1
BUSY_TIMEOUT_MS = 5000
MAX_LIMITE = 100
CONTAGENS = (
    "entregas",
    "validas",
    "rejeitadas",
    "falhas_tecnicas",
    "fotos_processadas",
    "fotos_rejeitadas",
)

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
}

SQL_INSERIR_RUN = """
INSERT INTO runs (
    run_id, inicio, fim, status, entregas, validas, rejeitadas,
    falhas_tecnicas, fotos_processadas, fotos_rejeitadas, avisos, health,
    recebido_em
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


class BancoInvalido(Exception):
    """Banco com schema mais novo que este código."""


class RunIdRepetido(Exception):
    """Já existe execução gravada com este run_id."""


def conectar(caminho: Path) -> sqlite3.Connection:
    """Abre o banco existente (mode=rw: nunca cria um arquivo novo pelo caminho).

    autocommit=True deixa as transações explícitas (BEGIN/COMMIT) em quem grava.
    """
    uri = f"{caminho.absolute().as_uri()}?mode=rw"
    conexao = sqlite3.connect(
        uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000, autocommit=True
    )
    try:
        conexao.execute("PRAGMA busy_timeout = 5000")
        conexao.execute("PRAGMA foreign_keys = ON")
        conexao.execute("PRAGMA journal_mode = WAL")
    except BaseException:
        conexao.close()
        raise
    conexao.row_factory = sqlite3.Row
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


def gravar_relatorio(
    conexao: sqlite3.Connection, relatorio: dict, recebido_em: str
) -> None:
    """Grava a execução e as rejeições numa transação: tudo ou nada.

    O relatório já foi validado (web/relatorio.py). BEGIN IMMEDIATE reserva a
    escrita antes da checagem do run_id, então duas gravações simultâneas do
    mesmo relatório não passam as duas pela checagem.
    """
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
    )
    linhas_rejeicao = [
        (relatorio["run_id"], r["linha"], r["campo"], r["valor"], r["motivo"])
        for r in relatorio["rejeicoes"]
    ]
    conexao.execute("BEGIN IMMEDIATE")
    try:
        existe = conexao.execute(
            "SELECT 1 FROM runs WHERE run_id = ?", (relatorio["run_id"],)
        ).fetchone()
        if existe:
            raise RunIdRepetido("run_id já registrado")
        conexao.execute(SQL_INSERIR_RUN, linha_run)
        conexao.executemany(SQL_INSERIR_REJEICAO, linhas_rejeicao)
        conexao.execute("COMMIT")
    except BaseException:
        _desfazer(conexao)
        raise


def _execucao(linha: sqlite3.Row) -> dict:
    """Texto lido do banco é dado não confiável: sai só como valor de JSON."""
    health = linha["health"]
    return {
        "run_id": linha["run_id"],
        "inicio": linha["inicio"],
        "fim": linha["fim"],
        "status": linha["status"],
        "contagens": {nome: linha[nome] for nome in CONTAGENS},
        "avisos": json.loads(linha["avisos"]),
        "health": None if health is None else json.loads(health),
        "rejeicoes_registradas": linha["rejeicoes_registradas"],
        "recebido_em": linha["recebido_em"],
    }


def listar_execucoes(
    conexao: sqlite3.Connection, limite: int, deslocamento: int
) -> list[dict]:
    """Mais recente primeiro; o limite é cortado em MAX_LIMITE."""
    limite = max(0, min(limite, MAX_LIMITE))
    linhas = conexao.execute(SQL_LISTAR, (limite, max(0, deslocamento)))
    return [_execucao(linha) for linha in linhas]

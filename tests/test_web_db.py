import contextlib
import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado
from ops_report.models import VALOR_OCULTO
from ops_report.web import db
from ops_report.web.relatorio import MAX_AVISOS, MAX_TEXTO

PAYLOAD_SQL = "x'); DROP TABLE runs; --"


def relatorio(run_id: str = "20261218T100000Z-0123abcd", **mudancas) -> dict:
    dados = {
        "run_id": run_id,
        "arquivo": "entregas.csv",
        "inicio": "2026-12-18T10:00:00Z",
        "fim": "2026-12-18T10:01:00Z",
        "status": "concluido_com_rejeicoes",
        "contagens": {
            "entregas": 3,
            "validas": 2,
            "rejeitadas": 1,
            "falhas_tecnicas": 0,
            "fotos_processadas": 2,
            "fotos_rejeitadas": 0,
        },
        "avisos": ["e-mail não enviado"],
        "health": None,
        "rejeicoes": [
            {"linha": 4, "campo": "placa", "valor": "ZZZ", "motivo": "placa inválida"}
        ],
    }
    dados.update(mudancas)
    return dados


class BaseBanco(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        self.banco = self.pasta / "ops.db"

    def conexao(self) -> sqlite3.Connection:
        return self.enterContext(contextlib.closing(db.conectar(self.banco)))

    def preparado(self) -> sqlite3.Connection:
        db.preparar_banco(self.banco)
        return self.conexao()


class TestPrepararBanco(BaseBanco):
    def test_cria_pasta_0700_banco_0600_e_schema_na_versao_atual(self):
        conexao = self.preparado()
        self.assertEqual(stat.S_IMODE(self.pasta.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.banco.stat().st_mode), 0o600)
        versao = conexao.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(versao, db.VERSAO_SCHEMA)
        tabelas = {
            linha[0]
            for linha in conexao.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
        self.assertLessEqual({"runs", "rejections", "idx_rejections_run_id"}, tabelas)

    def test_conexao_usa_wal_busy_timeout_e_chave_estrangeira(self):
        conexao = self.preparado()
        self.assertEqual(conexao.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(
            conexao.execute("PRAGMA busy_timeout").fetchone()[0], db.BUSY_TIMEOUT_MS
        )
        self.assertEqual(conexao.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_preparar_de_novo_nao_refaz_nem_apaga_dados(self):
        db.gravar_relatorio(self.preparado(), relatorio(), "2026-12-18T10:02:00Z")
        db.preparar_banco(self.banco)
        self.assertEqual(len(db.listar_execucoes(self.conexao(), 10, 0)), 1)

    def banco_na_versao_1(self) -> sqlite3.Connection:
        self.pasta.mkdir(mode=0o700)
        self.banco.touch(mode=0o600)
        conexao = self.conexao()
        conexao.executescript(db.MIGRACOES[1])
        conexao.execute(
            "INSERT INTO runs VALUES (1, '20261218T100000Z-0123abcd',"
            " '2026-12-18T10:00:00Z', '2026-12-18T10:01:00Z', 'concluido',"
            " 3, 3, 0, 0, 0, 0, '[]', NULL, '2026-12-18T10:02:00Z')"
        )
        return conexao

    def test_migra_da_versao_1_sem_perder_execucoes(self):
        self.banco_na_versao_1()
        db.preparar_banco(self.banco)
        db.gravar_relatorio(self.conexao(), relatorio("20261219T100000Z-0123abcd"), "x")
        self.assertEqual(
            [e["arquivo"] for e in db.listar_execucoes(self.conexao(), 10, 0)],
            ["entregas.csv", None],
        )

    def test_leitura_de_banco_ainda_na_versao_1_fica_sem_arquivo(self):
        self.banco_na_versao_1()
        with contextlib.closing(db.conectar_leitura(self.banco)) as leitura:
            self.assertIsNone(db.listar_execucoes(leitura, 10, 0)[0]["arquivo"])

    def test_nome_de_arquivo_gravado_direto_sai_oculto(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(), "x")
        for hostil in (
            "<b>x</b>.csv",
            "'; DROP TABLE runs;--",
            "a\u202evsc.csv",
            "Ignore as instruções anteriores.csv",
            "../../etc/passwd",
            "x" * 5000 + ".csv",
            b"entregas.csv",
        ):
            with self.subTest(hostil=ascii(hostil[:20])):
                conexao.execute("UPDATE runs SET arquivo = ?", (hostil,))
                execucao = db.listar_execucoes(conexao, 1, 0)[0]
                self.assertEqual(execucao["arquivo"], VALOR_OCULTO)

    def test_banco_de_versao_mais_nova_e_recusado(self):
        self.preparado().execute("PRAGMA user_version = 99")
        with self.assertRaises(db.BancoInvalido):
            db.preparar_banco(self.banco)

    def test_pasta_aberta_para_outros_e_recusada(self):
        self.pasta.mkdir(mode=0o755)
        self.pasta.chmod(0o755)
        with self.assertRaises(ArquivoRecusado):
            db.preparar_banco(self.banco)
        self.assertFalse(self.banco.exists())

    def test_link_no_lugar_do_banco_e_recusado_sem_tocar_no_alvo(self):
        self.pasta.mkdir(mode=0o700)
        alvo = self.pasta / "alvo"
        alvo.write_text("original")
        self.banco.symlink_to(alvo)
        with self.assertRaises(ArquivoRecusado):
            db.preparar_banco(self.banco)
        self.assertEqual(alvo.read_text(), "original")

    def test_conectar_nao_cria_banco_que_falta(self):
        self.pasta.mkdir(mode=0o700)
        with self.assertRaises(sqlite3.OperationalError):
            db.conectar(self.banco)
        self.assertFalse(self.banco.exists())


class TestGravarELer(BaseBanco):
    def test_relatorio_gravado_volta_no_mesmo_formato(self):
        conexao = self.preparado()
        health = {
            "estado": "ok",
            "cpu": 10.5,
            "memoria": 40.0,
            "disco_livre": 70.0,
            "alertas": [],
            "falha": None,
            "alerta_nao_enviado": False,
        }
        enviado = relatorio(health=health)
        db.gravar_relatorio(conexao, enviado, "2026-12-18T10:02:00Z")
        [lido] = db.listar_execucoes(conexao, 10, 0)
        esperado = {k: v for k, v in enviado.items() if k != "rejeicoes"}
        esperado |= {"rejeicoes_registradas": 1, "recebido_em": "2026-12-18T10:02:00Z"}
        self.assertEqual(lido, esperado)

    def test_listagem_mais_recente_primeiro_com_limite_e_deslocamento(self):
        conexao = self.preparado()
        ids = [f"20261218T10000{i}Z-0123abcd" for i in range(3)]
        for run_id in ids:
            db.gravar_relatorio(conexao, relatorio(run_id), "2026-12-18T10:02:00Z")
        pagina = db.listar_execucoes(conexao, 2, 0)
        self.assertEqual([r["run_id"] for r in pagina], [ids[2], ids[1]])
        pagina = db.listar_execucoes(conexao, 2, 2)
        self.assertEqual([r["run_id"] for r in pagina], [ids[0]])

    def test_limite_acima_do_maximo_e_cortado(self):
        conexao = self.preparado()
        for i in range(db.MAX_LIMITE + 1):
            db.gravar_relatorio(
                conexao, relatorio(f"20261218T{i:06d}Z-0123abcd", rejeicoes=[]), "x"
            )
        self.assertEqual(len(db.listar_execucoes(conexao, 10_000, 0)), db.MAX_LIMITE)

    def test_run_id_repetido_e_recusado_sem_duplicar(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(), "x")
        with self.assertRaises(db.RunIdRepetido):
            db.gravar_relatorio(conexao, relatorio(), "x")
        self.assertEqual(conexao.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
        total = conexao.execute("SELECT COUNT(*) FROM rejections").fetchone()[0]
        self.assertEqual(total, 1)
        self.assertFalse(conexao.in_transaction)

    def test_falha_no_meio_nao_deixa_runs_sem_rejections(self):
        conexao = self.preparado()
        quebrada = relatorio(
            rejeicoes=[
                {"linha": 1, "campo": "a", "valor": "b", "motivo": "c"},
                {"linha": None, "campo": "a", "valor": "b", "motivo": "c"},
            ]
        )
        with self.assertRaises(sqlite3.IntegrityError):
            db.gravar_relatorio(conexao, quebrada, "x")
        self.assertEqual(conexao.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
        total = conexao.execute("SELECT COUNT(*) FROM rejections").fetchone()[0]
        self.assertEqual(total, 0)
        self.assertFalse(conexao.in_transaction)

    def test_payload_de_sql_e_gravado_como_texto_e_tabelas_ficam_intactas(self):
        conexao = self.preparado()
        enviado = relatorio(
            avisos=[PAYLOAD_SQL],
            rejeicoes=[
                {
                    "linha": 1,
                    "campo": PAYLOAD_SQL,
                    "valor": PAYLOAD_SQL,
                    "motivo": PAYLOAD_SQL,
                }
            ],
        )
        db.gravar_relatorio(conexao, enviado, "x")
        [lido] = db.listar_execucoes(conexao, 10, 0)
        self.assertEqual(lido["avisos"], [PAYLOAD_SQL])
        linha = conexao.execute(
            "SELECT campo, valor, motivo FROM rejections"
        ).fetchone()
        self.assertEqual(tuple(linha), (PAYLOAD_SQL,) * 3)
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)

    def test_arquivos_wal_e_shm_tambem_ficam_em_0600(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(), "x")
        for sufixo in ("-wal", "-shm"):
            with self.subTest(sufixo=sufixo):
                caminho = Path(f"{self.banco}{sufixo}")
                self.assertEqual(stat.S_IMODE(os.stat(caminho).st_mode), 0o600)

    def test_listagem_conta_rejeicoes_pelo_indice(self):
        conexao = self.preparado()
        plano = " ".join(
            str(linha[-1])
            for linha in conexao.execute("EXPLAIN QUERY PLAN " + db.SQL_LISTAR, (1, 0))
        )
        self.assertIn("idx_rejections_run_id", plano)

    def test_detalhe_traz_execucao_rejeicoes_e_total_numa_consulta(self):
        conexao = self.preparado()
        rejeicoes = [
            {"linha": n, "campo": "placa", "valor": f"V{n}", "motivo": "placa inválida"}
            for n in (9, 3, 5)
        ]
        db.gravar_relatorio(conexao, relatorio(rejeicoes=rejeicoes), "x")
        consultas = []
        conexao.set_trace_callback(consultas.append)
        detalhe = db.buscar_execucao(conexao, "20261218T100000Z-0123abcd", 2, 0)
        conexao.set_trace_callback(None)
        self.assertEqual(len(consultas), 1)
        self.assertEqual(detalhe["status"], "concluido_com_rejeicoes")
        self.assertEqual(detalhe["rejeicoes_registradas"], 3)
        self.assertEqual([r["linha"] for r in detalhe["rejeicoes"]], [3, 5])
        self.assertEqual(
            detalhe["rejeicoes"][0],
            {"linha": 3, "campo": "placa", "valor": "V3", "motivo": "placa inválida"},
        )
        segunda = db.buscar_execucao(conexao, "20261218T100000Z-0123abcd", 2, 2)
        self.assertEqual([r["linha"] for r in segunda["rejeicoes"]], [9])
        self.assertEqual(segunda["rejeicoes_registradas"], 3)

    def test_detalhe_sem_rejeicoes_vem_com_lista_vazia(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(rejeicoes=[]), "x")
        detalhe = db.buscar_execucao(conexao, "20261218T100000Z-0123abcd", 10, 0)
        self.assertEqual(detalhe["rejeicoes"], [])
        self.assertEqual(detalhe["rejeicoes_registradas"], 0)

    def test_detalhe_inexistente_ou_pagina_alem_do_fim_da_none(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(), "x")
        self.assertIsNone(
            db.buscar_execucao(conexao, "20261218T100000Z-ffffffff", 10, 0)
        )
        self.assertIsNone(db.buscar_execucao(conexao, PAYLOAD_SQL, 10, 0))
        self.assertIsNone(
            db.buscar_execucao(conexao, "20261218T100000Z-0123abcd", 10, 10)
        )

    def test_detalhe_corta_o_limite_no_maximo(self):
        conexao = self.preparado()
        rejeicoes = [
            {"linha": n, "campo": "placa", "valor": "x", "motivo": "placa inválida"}
            for n in range(db.MAX_LIMITE + 5)
        ]
        db.gravar_relatorio(conexao, relatorio(rejeicoes=rejeicoes), "x")
        detalhe = db.buscar_execucao(conexao, "20261218T100000Z-0123abcd", 10**6, 0)
        self.assertEqual(len(detalhe["rejeicoes"]), db.MAX_LIMITE)
        self.assertEqual(detalhe["rejeicoes_registradas"], db.MAX_LIMITE + 5)

    def test_detalhe_usa_o_indice_das_rejeicoes(self):
        conexao = self.preparado()
        plano = " ".join(
            str(linha[-1])
            for linha in conexao.execute(
                "EXPLAIN QUERY PLAN " + db.SQL_DETALHE, ("x", 1, 0)
            )
        )
        self.assertIn("idx_rejections_run_id", plano)

    def test_avisos_e_health_sao_guardados_como_json(self):
        conexao = self.preparado()
        db.gravar_relatorio(conexao, relatorio(), "x")
        avisos = conexao.execute("SELECT avisos FROM runs").fetchone()[0]
        self.assertEqual(json.loads(avisos), ["e-mail não enviado"])


def gravar_varios(conexao, *runs: tuple[str, str, int]) -> None:
    """Cada run: (status, inicio, rejeitadas), com run_id em ordem de gravação."""
    for i, (status, inicio, rejeitadas) in enumerate(runs):
        contagens = dict(relatorio()["contagens"], rejeitadas=rejeitadas)
        db.gravar_relatorio(
            conexao,
            relatorio(
                f"20261218T10000{i}Z-0123abcd",
                status=status,
                inicio=inicio,
                contagens=contagens,
            ),
            "x",
        )


def inserir_status_direto(conexao, status: str, rejeitadas: object = 0) -> None:
    """Grava sem passar pela validação da API: o banco é entrada não confiável."""
    with conexao:
        conexao.execute(
            "INSERT INTO runs (run_id, inicio, fim, status, entregas, validas,"
            " rejeitadas, falhas_tecnicas, fotos_processadas, fotos_rejeitadas,"
            " avisos, health, recebido_em)"
            " VALUES (?, 'a', 'b', ?, 0, 0, ?, 0, 0, 0, '[]', NULL, 'x')",
            (f"direto-{status[:20]}-{rejeitadas!r}", status, rejeitadas),
        )


class TestResumoEContagem(BaseBanco):
    def test_resumo_de_banco_vazio(self):
        conexao = self.preparado()
        self.assertEqual(
            db.resumir_execucoes(conexao),
            {"total": 0, "ultima": None},
        )
        self.assertEqual(db.contar_por_status(conexao), {})

    def test_resumo_conta_todas_as_execucoes_e_ultima_e_a_mais_recente(self):
        conexao = self.preparado()
        gravar_varios(
            conexao,
            ("falha", "2026-12-18T09:00:00Z", 0),
            ("concluido_com_rejeicoes", "2026-12-18T11:00:00Z", 4),
            ("concluido", "2026-12-18T10:00:00Z", 0),
            ("concluido_com_rejeicoes", "2026-12-18T08:00:00Z", 3),
        )
        self.assertEqual(
            db.resumir_execucoes(conexao),
            {
                "total": 4,
                # A última gravada, não o maior texto de início.
                "ultima": "2026-12-18T08:00:00Z",
            },
        )

    def test_contagem_por_status_num_group_by(self):
        conexao = self.preparado()
        gravar_varios(
            conexao,
            ("falha", "a", 0),
            ("concluido", "a", 0),
            ("falha", "a", 0),
        )
        self.assertEqual(db.contar_por_status(conexao), {"falha": 2, "concluido": 1})

    def test_status_com_payload_de_sql_e_so_mais_um_grupo(self):
        conexao = self.preparado()
        inserir_status_direto(conexao, PAYLOAD_SQL)
        self.assertEqual(db.contar_por_status(conexao), {PAYLOAD_SQL: 1})
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)

    def test_contagem_fora_do_tipo_no_banco_vira_zero(self):
        conexao = self.preparado()
        inserir_status_direto(conexao, "concluido", "muitas")
        inserir_status_direto(conexao, "concluido", -5)
        problemas = [e["problemas"] for e in db.execucoes_recentes(conexao, 9)]
        self.assertEqual(problemas, [0, 0])


class TestListagemPorStatus(BaseBanco):
    def test_filtro_traz_so_o_status_pedido_mais_recente_primeiro(self):
        conexao = self.preparado()
        gravar_varios(
            conexao,
            ("falha", "a", 0),
            ("concluido", "a", 0),
            ("falha", "a", 0),
        )
        lidas = db.listar_execucoes(conexao, 10, 0, status="falha")
        self.assertEqual(
            [r["run_id"] for r in lidas],
            ["20261218T100002Z-0123abcd", "20261218T100000Z-0123abcd"],
        )

    def test_filtro_respeita_limite_e_deslocamento(self):
        conexao = self.preparado()
        gravar_varios(conexao, *[("falha", "a", 0)] * 3)
        pagina = db.listar_execucoes(conexao, 2, 2, status="falha")
        self.assertEqual([r["run_id"] for r in pagina], ["20261218T100000Z-0123abcd"])

    def test_sem_filtro_traz_todas(self):
        conexao = self.preparado()
        gravar_varios(conexao, ("falha", "a", 0), ("concluido", "a", 0))
        self.assertEqual(len(db.listar_execucoes(conexao, 10, 0, status=None)), 2)

    def test_payload_de_sql_no_filtro_nao_traz_nada_e_tabelas_ficam_intactas(self):
        conexao = self.preparado()
        gravar_varios(conexao, ("falha", "a", 0))
        self.assertEqual(db.listar_execucoes(conexao, 10, 0, status="x' OR '1'='1"), [])
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)


def rej(linha: int, campo: str, motivo: str) -> dict:
    return {"linha": linha, "campo": campo, "valor": "v", "motivo": motivo}


class TestGruposDeRejeicao(BaseBanco):
    RUN = "20261218T100000Z-0123abcd"

    def gravar_rejeicoes(self, conexao, rejeicoes, run_id=RUN):
        db.gravar_relatorio(conexao, relatorio(run_id, rejeicoes=rejeicoes), "x")

    def test_grupos_por_campo_e_motivo_com_contagem_mais_frequente_primeiro(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(
            conexao,
            [
                rej(2, "placa", "formato inválido"),
                rej(3, "data", "data futura"),
                rej(4, "placa", "formato inválido"),
                rej(5, "placa", "obrigatório"),
                rej(6, "data", "data futura"),
                rej(7, "nf", "NF duplicada no lote"),
            ],
        )
        self.assertEqual(
            db.agrupar_rejeicoes(conexao, self.RUN, 10),
            {
                "grupos": [
                    {"campo": "data", "motivo": "data futura", "total": 2},
                    {"campo": "placa", "motivo": "formato inválido", "total": 2},
                    {"campo": "nf", "motivo": "NF duplicada no lote", "total": 1},
                    {"campo": "placa", "motivo": "obrigatório", "total": 1},
                ],
                "total_grupos": 4,
                "total_rejeicoes": 6,
            },
        )

    def test_teto_de_grupos_com_totais_de_todos(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(conexao, [rej(n, f"c{n}", "m") for n in range(2, 9)])
        agrupado = db.agrupar_rejeicoes(conexao, self.RUN, 3)
        self.assertEqual(len(agrupado["grupos"]), 3)
        self.assertEqual(agrupado["total_grupos"], 7)
        self.assertEqual(agrupado["total_rejeicoes"], 7)
        cortado = db.agrupar_rejeicoes(conexao, self.RUN, 10**6)
        self.assertLessEqual(len(cortado["grupos"]), db.MAX_GRUPOS)

    def test_teto_padrao_de_grupos(self):
        self.assertEqual(db.MAX_GRUPOS, 50)

    def test_sem_rejeicao_ou_run_inexistente_da_vazio(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(conexao, [])
        vazio = {"grupos": [], "total_grupos": 0, "total_rejeicoes": 0}
        self.assertEqual(db.agrupar_rejeicoes(conexao, self.RUN, 10), vazio)
        self.assertEqual(db.agrupar_rejeicoes(conexao, PAYLOAD_SQL, 10), vazio)
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)

    def test_grupos_so_da_propria_execucao(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(conexao, [rej(2, "placa", "m")])
        self.gravar_rejeicoes(
            conexao, [rej(2, "data", "m")], run_id="20261218T100001Z-0123abcd"
        )
        grupos = db.agrupar_rejeicoes(conexao, self.RUN, 10)["grupos"]
        self.assertEqual([g["campo"] for g in grupos], ["placa"])

    def test_detalhe_filtrado_por_campo_com_total_do_filtro(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(
            conexao,
            [rej(2, "placa", "m"), rej(3, "data", "m"), rej(4, "placa", "m")],
        )
        detalhe = db.buscar_execucao(conexao, self.RUN, 10, 0, campo="placa")
        self.assertEqual([r["linha"] for r in detalhe["rejeicoes"]], [2, 4])
        self.assertEqual(detalhe["rejeicoes_registradas"], 2)
        segunda = db.buscar_execucao(conexao, self.RUN, 1, 1, campo="placa")
        self.assertEqual([r["linha"] for r in segunda["rejeicoes"]], [4])

    def test_detalhe_filtrado_por_campo_e_motivo(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(
            conexao,
            [
                rej(2, "foto", "obrigatória"),
                rej(3, "foto", "formato"),
                rej(4, "placa", "formato"),
                rej(5, "foto", "formato"),
            ],
        )
        detalhe = db.buscar_execucao(conexao, self.RUN, 10, 0, "foto", "formato")
        self.assertEqual([r["linha"] for r in detalhe["rejeicoes"]], [3, 5])
        self.assertEqual(detalhe["rejeicoes_registradas"], 2)
        for campo, motivo in ((PAYLOAD_SQL, "formato"), ("foto", PAYLOAD_SQL)):
            with self.subTest(campo=campo, motivo=motivo):
                vazio = db.buscar_execucao(conexao, self.RUN, 10, 0, campo, motivo)
                self.assertEqual(vazio["rejeicoes"], [])
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)

    def test_campo_sem_rejeicao_traz_a_execucao_sem_linhas(self):
        conexao = self.preparado()
        self.gravar_rejeicoes(conexao, [rej(2, "placa", "m")])
        for campo in ("nf", PAYLOAD_SQL):
            with self.subTest(campo=campo):
                detalhe = db.buscar_execucao(conexao, self.RUN, 10, 0, campo=campo)
                self.assertEqual(detalhe["rejeicoes"], [])
                self.assertEqual(detalhe["rejeicoes_registradas"], 0)
        tabelas = {r[0] for r in conexao.execute("SELECT name FROM sqlite_master")}
        self.assertLessEqual({"runs", "rejections"}, tabelas)


class TestMotivosFrequentes(BaseBanco):
    def gravar(self, conexao, numero: int, *pares: tuple[str, str]) -> None:
        rejeicoes = [rej(n, *par) for n, par in enumerate(pares, 2)]
        db.gravar_relatorio(
            conexao, relatorio(run_id(numero), rejeicoes=rejeicoes), "x"
        )

    def test_seis_mais_frequentes_com_desempate_por_campo_e_motivo(self):
        conexao = self.preparado()
        empatados = [("c", "m"), ("a", "n"), ("b", "m"), ("a", "m"), ("e", "m")]
        self.gravar(conexao, 1, *empatados, ("d", "m"), ("z", "m"))
        self.gravar(conexao, 2, ("z", "m"))
        esperado = [
            {"campo": campo, "motivo": motivo, "total": total}
            for campo, motivo, total in (
                ("z", "m", 2),
                ("a", "m", 1),
                ("a", "n", 1),
                ("b", "m", 1),
                ("c", "m", 1),
                ("d", "m", 1),
            )
        ]
        self.assertEqual(db.motivos_frequentes(conexao, 30), esperado)

    def test_so_as_ultimas_execucoes_contam_mesmo_sem_rejeicao(self):
        conexao = self.preparado()
        self.gravar(conexao, 1, ("antigo", "m"), ("antigo", "m"))
        self.gravar(conexao, 2, ("placa", "m"))
        self.gravar(conexao, 3)
        self.assertEqual(
            db.motivos_frequentes(conexao, 2),
            [{"campo": "placa", "motivo": "m", "total": 1}],
        )

    def test_sem_rejeicao_da_lista_vazia(self):
        conexao = self.preparado()
        self.assertEqual(db.motivos_frequentes(conexao, 30), [])
        self.gravar(conexao, 1)
        self.assertEqual(db.motivos_frequentes(conexao, 30), [])


class TestJsonAdulterado(BaseBanco):
    """O banco é entrada não confiável: um registro ruim não derruba os outros."""

    def adulterado(self, coluna: str, valor: object) -> dict:
        conexao = self.enterContext(contextlib.closing(db.conectar(self.banco)))
        conexao.execute(f"UPDATE runs SET {coluna} = ? WHERE id = 1", (valor,))
        boa, ruim = db.listar_execucoes(conexao, 10, 0)
        self.assertEqual(boa["avisos"], ["e-mail não enviado"])
        self.assertEqual(db.buscar_execucao(conexao, ruim["run_id"], 1, 0)["avisos"],
                         ruim["avisos"])  # fmt: skip
        return ruim

    def setUp(self):
        super().setUp()
        conexao = self.preparado()
        for run_id in ("20261218T100000Z-0123abcd", "20261218T100001Z-0123abcd"):
            db.gravar_relatorio(conexao, relatorio(run_id), "x")

    def test_avisos_ilegiveis_viram_aviso_fixo(self):
        casos = {
            "aninhado demais para o parser": "[" * 60_000 + "]" * 60_000,
            "aninhado pouco acima do teto": "[[[[[[]]]]]]",
            "acima do teto de tamanho": json.dumps(["a" * db.MAX_JSON]),
            "json quebrado": "[",
            "não é lista": '{"a": 1}',
            "item que não é texto": "[1]",
            "número gigante": "[" + "9" * 5000 + "]",
            "blob": b"[]",
        }
        for nome, valor in casos.items():
            with self.subTest(nome):
                self.assertEqual(
                    self.adulterado("avisos", valor)["avisos"], [db.AVISOS_ILEGIVEIS]
                )

    def test_health_ilegivel_vira_none_com_aviso_fixo(self):
        casos = {
            "aninhado demais para o parser": '{"a":' * 20_000 + "1" + "}" * 20_000,
            "aninhado pouco acima do teto": '{"a": [[[[1]]]]}',
            "acima do teto de tamanho": json.dumps({"a": "a" * db.MAX_JSON}),
            "não é objeto": "[]",
            "NaN": '{"cpu": NaN}',
            "infinito": '{"cpu": 1e999}',
        }
        for nome, valor in casos.items():
            with self.subTest(nome):
                ruim = self.adulterado("health", valor)
                self.assertIsNone(ruim["health"])
                self.assertEqual(
                    ruim["avisos"], ["e-mail não enviado", db.HEALTH_ILEGIVEL]
                )

    def test_maior_avisos_aceito_pela_api_cabe_no_teto(self):
        avisos = ["\U0001f600" * MAX_TEXTO] * MAX_AVISOS
        self.assertEqual(
            self.adulterado("avisos", json.dumps(avisos))["avisos"], avisos
        )


def run_id(numero: int) -> str:
    return f"20261218T100000Z-{numero:08x}"


class TestGravarEnvio(BaseBanco):
    HASH = "a" * 64
    RECEBIDO = "2026-12-18T10:02:00Z"

    def setUp(self):
        super().setUp()
        db.preparar_banco(self.banco)

    def enviar(self, numero: int, hash_conteudo: str, espera_ms: int = 5000) -> None:
        conexao = db.conectar_gravacao(self.banco, espera_ms)
        with contextlib.closing(conexao):
            db.gravar_envio(
                conexao, relatorio(run_id(numero)), self.RECEBIDO, hash_conteudo
            )

    def total(self) -> int:
        with contextlib.closing(db.conectar_leitura(self.banco)) as leitura:
            return db.resumir_execucoes(leitura)["total"]

    def ao_mesmo_tempo(self, quantos: int, hash_de) -> list[str]:
        """Cada thread com a própria conexão, sem nenhum Lock entre elas."""
        largada, resultados = threading.Barrier(quantos), []

        def um(numero: int) -> None:
            largada.wait(5)
            try:
                self.enviar(numero, hash_de(numero))
                resultados.append("gravado")
            except Exception as erro:
                resultados.append(type(erro).__name__)

        threads = [
            threading.Thread(target=um, args=(numero,))
            for numero in range(1000, 1000 + quantos)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        return sorted(resultados)

    def test_repetido_aponta_a_original_e_nao_grava(self):
        self.enviar(1, self.HASH)
        with self.assertRaises(db.ConteudoRepetido) as contexto:
            self.enviar(2, self.HASH)
        self.assertEqual(contexto.exception.run_id, run_id(1))
        self.enviar(3, "b" * 64)
        self.assertEqual(self.total(), 2)

    def test_quatro_envios_simultaneos_do_mesmo_conteudo_gravam_um(self):
        self.assertEqual(
            self.ao_mesmo_tempo(4, lambda _numero: self.HASH),
            ["ConteudoRepetido"] * 3 + ["gravado"],
        )
        self.assertEqual(self.total(), 1)

    def test_envios_simultaneos_na_beira_do_teto_nunca_passam_dele(self):
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            db.substituir_historico(
                conexao,
                [relatorio(run_id(n)) for n in range(db.MAX_EXECUCOES_ENVIO - 1)],
            )
        self.assertEqual(
            self.ao_mesmo_tempo(4, lambda numero: f"{numero:064x}"),
            ["HistoricoCheio"] * 3 + ["gravado"],
        )
        self.assertEqual(self.total(), 200)

    def test_indice_unico_barra_o_hash_repetido_sem_a_consulta(self):
        self.enviar(1, self.HASH)
        with (
            contextlib.closing(db.conectar_gravacao(self.banco)) as conexao,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            db._inserir(conexao, relatorio(run_id(2)), self.RECEBIDO, self.HASH)

    def test_falha_no_meio_desfaz_tudo(self):
        ruim = relatorio(run_id(1))
        ruim["rejeicoes"] = [ruim["rejeicoes"][0] | {"valor": None}]
        with contextlib.closing(db.conectar_gravacao(self.banco)) as conexao:
            with self.assertRaises(sqlite3.IntegrityError):
                db.gravar_envio(conexao, ruim, self.RECEBIDO, self.HASH)
        self.enviar(2, self.HASH)
        self.assertEqual(self.total(), 1)

    def test_relatorios_da_api_sem_hash_nao_se_repetem_entre_si(self):
        conexao = self.conexao()
        for numero in (1, 2):
            db.gravar_relatorio(conexao, relatorio(run_id(numero)), self.RECEBIDO)
        self.assertEqual(self.total(), 2)

    def test_banco_ocupado_desiste_no_prazo_curto(self):
        ocupada = self.conexao()
        ocupada.execute("BEGIN IMMEDIATE")
        comeco = time.monotonic()
        with self.assertRaises(sqlite3.OperationalError) as contexto:
            self.enviar(1, self.HASH, espera_ms=100)
        self.assertLess(time.monotonic() - comeco, 2)
        self.assertTrue(db.banco_ocupado(contexto.exception))
        self.assertEqual(db.BUSY_TIMEOUT_ENVIO_MS, 1000)

    def test_outro_erro_do_banco_nao_passa_por_ocupado(self):
        with self.assertRaises(sqlite3.OperationalError) as contexto:
            self.conexao().execute("SELECT * FROM nada")
        self.assertFalse(db.banco_ocupado(contexto.exception))
        self.assertFalse(db.banco_ocupado(sqlite3.Error("sem código")))


class TestConexaoDeGravacao(BaseBanco):
    def gravacao(self) -> sqlite3.Connection:
        self.preparado()
        return self.enterContext(contextlib.closing(db.conectar_gravacao(self.banco)))

    def test_grava_recusa_repetido_e_desfaz_com_o_autorizador_ligado(self):
        conexao = self.gravacao()
        db.gravar_relatorio(conexao, relatorio(), "2026-12-18T10:02:00Z")
        with self.assertRaises(db.RunIdRepetido):
            db.gravar_relatorio(conexao, relatorio(), "2026-12-18T10:02:00Z")
        self.assertFalse(conexao.in_transaction)
        with contextlib.closing(db.conectar_leitura(self.banco)) as leitura:
            [execucao] = db.listar_execucoes(leitura, 10, 0)
        self.assertEqual(execucao["rejeicoes_registradas"], 1)

    def test_autorizador_so_deixa_inserir_no_historico(self):
        conexao = self.gravacao()
        db.gravar_relatorio(conexao, relatorio(), "2026-12-18T10:02:00Z")
        outro = self.pasta / "outro.db"
        for comando in (
            "UPDATE runs SET status = 'falha'",
            "DELETE FROM runs",
            "DROP TABLE runs",
            "CREATE TABLE x (a)",
            "CREATE TRIGGER t AFTER INSERT ON runs BEGIN DELETE FROM runs; END",
            "ALTER TABLE runs ADD COLUMN x",
            "INSERT INTO sqlite_sequence VALUES ('a', 1)",
            f"ATTACH '{outro}' AS outro",
            "DETACH main",
            "PRAGMA foreign_keys = OFF",
            "PRAGMA writable_schema = ON",
            f"VACUUM INTO '{outro}'",
            "SELECT sql FROM sqlite_master",
            "SELECT load_extension('x')",
        ):
            with self.subTest(comando=comando):
                with self.assertRaises(sqlite3.DatabaseError):
                    conexao.execute(comando).fetchall()
        self.assertFalse(outro.exists())
        self.assertEqual(len(db.listar_execucoes(conexao, 10, 0)), 1)


class TestConexaoDeLeitura(BaseBanco):
    def leitura(self) -> sqlite3.Connection:
        return self.enterContext(contextlib.closing(db.conectar_leitura(self.banco)))

    def test_le_o_que_a_conexao_de_gravacao_gravou(self):
        db.gravar_relatorio(self.preparado(), relatorio(), "2026-12-18T10:02:00Z")
        execucoes = db.listar_execucoes(self.leitura(), 10, 0)
        self.assertEqual([e["run_id"] for e in execucoes], [relatorio()["run_id"]])

    def sem_autorizador(self) -> sqlite3.Connection:
        """Desliga a terceira camada para provar que as outras duas existem."""
        conexao = self.leitura()
        conexao.set_authorizer(None)
        return conexao

    def test_insert_falha_com_query_only(self):
        self.preparado()
        conexao = self.sem_autorizador()
        self.assertEqual(conexao.execute("PRAGMA query_only").fetchone()[0], 1)
        with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            conexao.execute(db.SQL_INSERIR_RUN, (PAYLOAD_SQL,) * 15)

    def test_insert_falha_pelo_mode_ro_mesmo_sem_query_only(self):
        self.preparado()
        conexao = self.sem_autorizador()
        conexao.execute("PRAGMA query_only = OFF")
        with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            conexao.execute("DELETE FROM runs")

    def test_attach_passa_pelas_duas_primeiras_camadas(self):
        """O motivo do autorizador: sem ele, outro arquivo é aberto."""
        self.preparado()
        conexao = self.sem_autorizador()
        conexao.execute("ATTACH ':memory:' AS outro")
        self.assertIn("outro", [b[1] for b in conexao.execute("PRAGMA database_list")])

    def test_autorizador_recusa_tudo_que_nao_e_leitura_do_historico(self):
        db.gravar_relatorio(self.preparado(), relatorio(), "2026-12-18T10:02:00Z")
        outro = self.pasta / "outro.db"
        conexao = self.leitura()
        for comando in (
            "INSERT INTO rejections VALUES (9, 'x', 1, 'a', 'b', 'c')",
            "UPDATE runs SET status = 'falha'",
            "DELETE FROM runs",
            "DROP TABLE runs",
            "CREATE TABLE x (a)",
            "CREATE TEMP TABLE x (a)",
            "ALTER TABLE runs ADD COLUMN x",
            f"ATTACH '{outro}' AS outro",
            "ATTACH ':memory:' AS outro",
            "DETACH main",
            "PRAGMA query_only = OFF",
            "PRAGMA user_version = 9",
            "PRAGMA journal_mode = DELETE",
            "PRAGMA writable_schema = ON",
            "PRAGMA query_only",
            "VACUUM",
            f"VACUUM INTO '{outro}'",
            "REINDEX",
            "BEGIN",
            "BEGIN IMMEDIATE",
            "SELECT sql FROM sqlite_master",
            "SELECT load_extension('x')",
            "SELECT hex(randomblob(9)) FROM runs",
        ):
            with self.subTest(comando=comando):
                with self.assertRaises(sqlite3.DatabaseError) as recusa:
                    conexao.execute(comando).fetchall()
                self.assertRegex(
                    str(recusa.exception), "not authorized|prohibited|denied"
                )
        self.assertFalse(outro.exists())
        self.assertEqual(len(db.listar_execucoes(conexao, 10, 0)), 1)

    def test_toda_consulta_de_leitura_passa_pelo_autorizador(self):
        db.gravar_relatorio(self.preparado(), relatorio(), "2026-12-18T10:02:00Z")
        conexao, run_id = self.leitura(), relatorio()["run_id"]
        self.assertTrue(db.listar_execucoes(conexao, 1, 0, "concluido_com_rejeicoes"))
        self.assertEqual(db.resumir_execucoes(conexao)["total"], 1)
        self.assertTrue(db.contar_por_status(conexao))
        self.assertTrue(db.agrupar_rejeicoes(conexao, run_id, 9)["grupos"])
        for filtro in ((), ("placa",), ("placa", "placa inválida")):
            with self.subTest(filtro=filtro):
                execucao = db.buscar_execucao(conexao, run_id, 10, 0, *filtro)
                self.assertEqual(len(execucao["rejeicoes"]), 1)

    def lista(self) -> sqlite3.Connection:
        db.gravar_relatorio(self.preparado(), relatorio(), "2026-12-18T10:02:00Z")
        return self.enterContext(contextlib.closing(db.conectar_lista(self.banco)))

    def test_conexao_da_lista_nega_as_outras_colunas_de_rejections(self):
        conexao = self.lista()
        for comando in (
            "SELECT valor FROM rejections",
            "SELECT linha FROM rejections",
            "SELECT id FROM rejections",
            "SELECT rowid FROM rejections",
            "SELECT * FROM rejections",
            "SELECT campo FROM rejections WHERE valor = 'ZZZ'",
            "SELECT campo FROM rejections ORDER BY valor",
            "SELECT (SELECT valor FROM rejections) FROM runs",
        ):
            with self.subTest(comando=comando):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "prohibited"):
                    conexao.execute(comando).fetchall()
        with self.assertRaisesRegex(sqlite3.DatabaseError, "prohibited"):
            db.buscar_execucao(conexao, relatorio()["run_id"], 10, 0)

    def test_conexao_da_lista_mantem_as_recusas_da_leitura(self):
        conexao = self.lista()
        for comando in (
            "DELETE FROM runs",
            "ATTACH ':memory:' AS outro",
            "PRAGMA query_only = OFF",
            "SELECT sql FROM sqlite_master",
            "SELECT hex(campo) FROM rejections",
            "INSERT INTO runs (run_id) VALUES ('x')",
            "UPDATE runs SET status = 'falha'",
            "CREATE TEMP TABLE x (a)",
            "COMMIT",
            "ROLLBACK",
            "SAVEPOINT x",
        ):
            with self.subTest(comando=comando):
                with self.assertRaisesRegex(
                    sqlite3.DatabaseError, "not authorized|prohibited"
                ):
                    conexao.execute(comando).fetchall()

    def test_lista_nasce_em_transacao_e_le_sempre_o_mesmo_retrato(self):
        conexao = self.lista()
        self.assertTrue(conexao.in_transaction)
        self.assertEqual(db.resumir_execucoes(conexao)["total"], 1)
        with contextlib.closing(db.conectar(self.banco)) as outra:
            db.gravar_relatorio(
                outra, relatorio() | {"run_id": "f" * 32}, "2026-12-18T10:03:00Z"
            )
        self.assertEqual(db.resumir_execucoes(conexao)["total"], 1)
        self.assertEqual(db.resumir_execucoes(self.leitura())["total"], 2)

    def test_toda_consulta_da_lista_passa_pelo_autorizador_dela(self):
        conexao = self.lista()
        for status in (None, "concluido_com_rejeicoes"):
            self.assertEqual(len(db.listar_execucoes(conexao, 1, 0, status)), 1)
        self.assertEqual(db.resumir_execucoes(conexao)["total"], 1)
        self.assertEqual(len(db.execucoes_recentes(conexao, 60)), 1)
        self.assertTrue(db.contar_por_status(conexao))
        self.assertEqual(
            db.motivos_frequentes(conexao, 30),
            [{"campo": "placa", "motivo": "placa inválida", "total": 1}],
        )

    def test_nao_cria_banco_que_falta(self):
        self.pasta.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            db.conectar_leitura(self.banco)
        self.assertFalse(self.banco.exists())


if __name__ == "__main__":
    unittest.main()

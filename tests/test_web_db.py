import contextlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado
from ops_report.web import db

PAYLOAD_SQL = "x'); DROP TABLE runs; --"


def relatorio(run_id: str = "20261218T100000Z-0123abcd", **mudancas) -> dict:
    dados = {
        "run_id": run_id,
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


if __name__ == "__main__":
    unittest.main()

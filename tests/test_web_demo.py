import contextlib
import io
import os
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from ops_report.config import BANCO_DEMO, BANCO_PADRAO
from ops_report.models import VALOR_OCULTO, exibir_valor
from ops_report.web import db, demo
from tests.test_web_db import relatorio


class TesteCriarHistorico(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.historico = demo.criar_historico()

    def test_sempre_o_mesmo_com_run_id_unico_e_em_ordem(self):
        self.assertEqual(demo.criar_historico(), self.historico)
        ids = [r["run_id"] for r in self.historico]
        self.assertEqual(len(set(ids)), demo.QTD_EXECUCOES)
        self.assertEqual(ids, sorted(ids))

    def test_tem_todos_os_status_e_contagens_que_fecham(self):
        status = Counter(r["status"] for r in self.historico)
        self.assertEqual(len(status), 4)
        self.assertEqual(status["falha"], len(demo.EXECUCOES_COM_FALHA))
        for execucao in self.historico:
            c = execucao["contagens"]
            self.assertEqual(c["entregas"], c["validas"] + c["rejeitadas"])

    def test_sem_payload_hostil_por_padrao(self):
        texto = repr(self.historico)
        for trecho in ("<script", "DROP TABLE", "Ignore as", "etc/passwd"):
            self.assertNotIn(trecho, texto)

    def test_com_hostil_os_ataques_entram_e_ficam_ocultos_na_exibicao(self):
        hostil = demo.criar_historico(hostil=True)
        self.assertEqual(hostil[:-1], self.historico)
        rejeicoes = hostil[-1]["rejeicoes"]
        self.assertGreaterEqual(len(rejeicoes), 4)
        for r in rejeicoes:
            with self.subTest(campo=r["campo"]):
                self.assertEqual(exibir_valor(r["campo"], r["valor"]), VALOR_OCULTO)


class TesteMain(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        self.banco = self.pasta / "demo.db"
        self.enterContext(mock.patch.object(demo, "BANCO_DEMO", self.banco))
        # Poucas execuções: a geração completa já é coberta acima.
        self.enterContext(mock.patch.object(demo, "QTD_EXECUCOES", 5))

    def rodar(self, *argv: str) -> tuple[int, str]:
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(saida):
            codigo = demo.main(list(argv))
        return codigo, saida.getvalue()

    def total(self, banco: Path | None = None) -> int:
        with contextlib.closing(db.conectar_leitura(banco or self.banco)) as conexao:
            return db.resumir_execucoes(conexao)["total"]

    def test_regenera_sem_acumular_e_em_0600(self):
        self.assertEqual(self.rodar("--hostil")[0], 0)
        self.assertEqual(self.total(), 6)
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.total(), 5)
        self.assertEqual(self.banco.stat().st_mode & 0o777, 0o600)

    def test_nao_toca_no_historico_de_verdade(self):
        self.assertNotEqual(BANCO_DEMO, BANCO_PADRAO)
        self.assertEqual(BANCO_DEMO.parent, BANCO_PADRAO.parent)
        oficial = self.pasta / "ops-report.db"
        db.preparar_banco(oficial)
        with contextlib.closing(db.conectar(oficial)) as conexao:
            db.gravar_relatorio(conexao, relatorio(), "x")
        self.assertEqual(self.rodar()[0], 0)
        self.assertEqual(self.total(oficial), 1)
        with self.assertRaises(SystemExit):
            self.rodar("--banco", str(oficial))

    def test_erro_no_meio_mantem_o_historico_anterior(self):
        self.rodar()
        original, chamadas = db._inserir, []

        def falhar_no_terceiro(*args):
            chamadas.append(1)
            if len(chamadas) == 3:
                raise sqlite3.OperationalError("SEGREDO_TESTE_9831")
            original(*args)

        with mock.patch.object(db, "_inserir", falhar_no_terceiro):
            codigo, saida = self.rodar()
        self.assertEqual(codigo, 1)
        self.assertNotIn("SEGREDO_TESTE_9831", saida)
        self.assertEqual(self.total(), 5)

    def test_banco_que_e_link_e_recusado(self):
        self.pasta.mkdir(mode=0o700)
        alvo = self.pasta.parent / "alvo.db"
        alvo.touch()
        os.symlink(alvo, self.banco)
        codigo, saida = self.rodar()
        self.assertEqual(codigo, 1)
        self.assertIn("recusado", saida)
        self.assertEqual(alvo.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()

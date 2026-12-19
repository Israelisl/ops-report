import fcntl
import os
import shutil
import sqlite3
import stat
import subprocess  # nosec B404
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SCRIPT = RAIZ / "scripts" / "backup_db.sh"
TEMPO_MAXIMO = 30
DIA = 86400
REGISTROS = [
    ("20261218T060000Z-ab12cd34", "concluido"),
    ("20261219T060000Z-0f0f0f0f", "falhou"),
]


@unittest.skipUnless(shutil.which("sqlite3"), "sqlite3 (CLI) não instalado")
class TesteBackup(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.base = Path(temporaria.name)
        self.raiz = self.base / "projeto"
        (self.raiz / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.raiz / "scripts" / "backup_db.sh")
        self.dados = self.raiz / "data"
        self.dados.mkdir(mode=0o700)
        self.banco = self.dados / "ops-report.db"
        self.backups = self.raiz / "backups"
        self.outra_pasta = self.base / "outra"
        self.outra_pasta.mkdir()
        hoje = datetime.now(UTC).strftime("%Y-%m-%d")
        self.backup_de_hoje = self.backups / f"ops-{hoje}.db"

    def criar_banco(self) -> None:
        with sqlite3.connect(self.banco) as conexao:
            conexao.execute("PRAGMA journal_mode=WAL")
            conexao.execute(
                "CREATE TABLE execucoes (run_id TEXT PRIMARY KEY, status TEXT)"
            )
            conexao.executemany("INSERT INTO execucoes VALUES (?, ?)", REGISTROS)
        conexao.close()

    def rodar(self, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 B607
            ["bash", str(self.raiz / "scripts" / "backup_db.sh")],
            cwd=self.outra_pasta,
            env={"PATH": os.environ["PATH"]} | extra,
            capture_output=True,
            text=True,
            timeout=TEMPO_MAXIMO,
            check=False,
        )

    def registros(self, caminho: Path) -> list[tuple[str, str]]:
        conexao = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True)
        try:
            return conexao.execute(
                "SELECT run_id, status FROM execucoes ORDER BY run_id"
            ).fetchall()
        finally:
            conexao.close()

    def test_grava_backup_do_dia_em_0600_dentro_de_backups_0700(self):
        self.criar_banco()
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(stat.S_IMODE(self.backups.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.backup_de_hoje.stat().st_mode), 0o600)
        self.assertEqual(
            [p.name for p in self.backups.glob("ops-*")], [self.backup_de_hoje.name]
        )

    def test_backup_restaurado_num_banco_novo_devolve_os_mesmos_registros(self):
        self.criar_banco()
        self.assertEqual(self.rodar().returncode, 0)
        restaurado = self.base / "restaurado" / "ops-report.db"
        restaurado.parent.mkdir()
        shutil.copy(self.backup_de_hoje, restaurado)
        self.assertEqual(self.registros(restaurado), REGISTROS)
        self.assertEqual(self.registros(restaurado), self.registros(self.banco))

    def test_pasta_backups_existente_com_modo_largo_volta_para_0700(self):
        self.criar_banco()
        self.backups.mkdir(mode=0o755)
        self.backups.chmod(0o755)
        self.assertEqual(self.rodar().returncode, 0)
        self.assertEqual(stat.S_IMODE(self.backups.stat().st_mode), 0o700)

    def test_apaga_so_backups_com_mais_de_14_dias(self):
        self.criar_banco()
        self.backups.mkdir(mode=0o700)
        antigo = self.backups / "ops-2026-11-01.db"
        recente = self.backups / "ops-2026-12-10.db"
        outro = self.backups / "anotacoes.db"
        for caminho in (antigo, recente, outro):
            caminho.write_text("x")
        os.utime(antigo, (time.time() - 20 * DIA,) * 2)
        os.utime(recente, (time.time() - 10 * DIA,) * 2)
        os.utime(outro, (time.time() - 20 * DIA,) * 2)
        self.assertEqual(self.rodar().returncode, 0)
        self.assertFalse(antigo.exists())
        self.assertTrue(recente.exists())
        self.assertTrue(outro.exists())

    def test_link_com_nome_de_backup_nao_e_seguido_na_limpeza(self):
        self.criar_banco()
        self.backups.mkdir(mode=0o700)
        alvo = self.base / "alvo.db"
        alvo.write_text("original")
        link = self.backups / "ops-2026-11-01.db"
        link.symlink_to(alvo)
        os.utime(link, (time.time() - 20 * DIA,) * 2, follow_symlinks=False)
        self.assertEqual(self.rodar().returncode, 0)
        self.assertEqual(alvo.read_text(), "original")

    def test_backup_do_dia_que_e_link_e_trocado_sem_escrever_no_alvo(self):
        self.criar_banco()
        self.backups.mkdir(mode=0o700)
        alvo = self.base / "alvo.db"
        alvo.write_text("original")
        self.backup_de_hoje.symlink_to(alvo)
        self.assertEqual(self.rodar().returncode, 0)
        self.assertEqual(alvo.read_text(), "original")
        self.assertFalse(self.backup_de_hoje.is_symlink())
        self.assertEqual(self.registros(self.backup_de_hoje), REGISTROS)

    def test_banco_ausente_sai_com_1_sem_criar_banco(self):
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("banco", resultado.stderr)
        self.assertFalse(self.banco.exists())
        self.assertFalse(self.backups.exists())

    def test_banco_que_e_link_sai_com_1_sem_copiar(self):
        alvo = self.base / "outro.db"
        sqlite3.connect(alvo).close()
        self.banco.symlink_to(alvo)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertFalse(self.backups.exists())

    def test_backups_que_e_link_sai_com_1_sem_escrever_no_alvo(self):
        self.criar_banco()
        alvo = self.base / "alvo"
        alvo.mkdir()
        self.backups.symlink_to(alvo)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("link", resultado.stderr)
        self.assertEqual(list(alvo.iterdir()), [])

    def test_falha_do_sqlite_nao_deixa_temporario_nem_backup(self):
        self.banco.write_text("isto não é um banco sqlite")
        resultado = self.rodar()
        self.assertNotEqual(resultado.returncode, 0)
        sobras = [p.name for p in self.backups.iterdir() if p.name != ".backup.lock"]
        self.assertEqual(sobras, [])

    def test_segunda_chamada_simultanea_sai_sem_copiar(self):
        self.criar_banco()
        self.backups.mkdir(mode=0o700)
        trava = self.backups / ".backup.lock"
        with open(trava, "a") as arquivo:
            fcntl.flock(arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("outra execução", resultado.stderr)
        self.assertFalse(self.backup_de_hoje.exists())

    def test_como_root_sai_sem_copiar(self):
        self.criar_banco()
        falsos = self.base / "falsos"
        falsos.mkdir()
        id_falso = falsos / "id"
        id_falso.write_text("#!/usr/bin/env bash\necho 0\n")
        id_falso.chmod(0o700)
        resultado = self.rodar(PATH=f"{falsos}:{os.environ['PATH']}")
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("root", resultado.stderr)
        self.assertFalse(self.backups.exists())

    def test_script_usa_modo_estrito_e_umask_077(self):
        texto = SCRIPT.read_text()
        self.assertIn("set -euo pipefail", texto)
        self.assertIn("umask 077", texto)


if __name__ == "__main__":
    unittest.main()

import os
import shutil
import stat
import subprocess  # nosec B404
import tempfile
import time
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SCRIPT = RAIZ / "scripts" / "run_daily.sh"
TEMPO_MAXIMO = 30
ANTIGO = time.time() - 40 * 86400
RUN_ANTIGO = "20261101T060000Z-ab12cd34"
RUN_RECENTE = "20261217T060000Z-0f0f0f0f"

# Faz o papel do python do venv: registra a chamada, cria um arquivo (para
# conferir o umask), espera se pedido e sai com o código pedido.
PYTHON_FALSO = """#!/usr/bin/env bash
echo "$PWD $*" >> "$CHAMADAS"
: > "$PWD/criado-pelo-python"
sleep "${FALSO_DORMIR:-0}"
exit "${FALSO_CODIGO:-0}"
"""
ACTIVATE_FALSO = 'PATH="$(dirname "${BASH_SOURCE[0]}"):$PATH"\n'


class BaseRunDaily(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.base = Path(temporaria.name)
        self.raiz = self.base / "projeto"
        (self.raiz / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.raiz / "scripts" / "run_daily.sh")
        binarios = self.raiz / ".venv" / "bin"
        binarios.mkdir(parents=True)
        (binarios / "activate").write_text(ACTIVATE_FALSO)
        python = binarios / "python"
        python.write_text(PYTHON_FALSO)
        python.chmod(0o700)
        self.chamadas = self.base / "chamadas.txt"
        self.outra_pasta = self.base / "outra"
        self.outra_pasta.mkdir()
        self.dados = self.raiz / "data"
        self.saida = self.dados / "output"

    def ambiente(self, **extra: str) -> dict[str, str]:
        return {"PATH": os.environ["PATH"], "CHAMADAS": str(self.chamadas)} | extra

    def rodar(self, *argumentos: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 B607
            ["bash", str(self.raiz / "scripts" / "run_daily.sh"), *argumentos],
            cwd=self.outra_pasta,
            env=self.ambiente(**extra),
            capture_output=True,
            text=True,
            timeout=TEMPO_MAXIMO,
            check=False,
        )

    def chamadas_feitas(self) -> list[str]:
        if not self.chamadas.exists():
            return []
        return self.chamadas.read_text().splitlines()


class TesteExecucao(BaseRunDaily):
    def test_de_qualquer_pasta_roda_o_executar_na_raiz_e_repassa_o_codigo(self):
        for codigo in ("0", "1", "2"):
            with self.subTest(codigo=codigo):
                resultado = self.rodar(FALSO_CODIGO=codigo)
                self.assertEqual(resultado.returncode, int(codigo))
                self.assertIn(f"terminou com código {codigo}", resultado.stdout)
                self.assertRegex(resultado.stdout, r"[0-9-]{10}T[0-9:]{8}Z")
        self.assertEqual(
            self.chamadas_feitas(), [f"{self.raiz} -m ops_report executar"] * 3
        )

    def test_argumentos_sao_repassados_ao_executar(self):
        self.rodar("--nivel-log", "DEBUG")
        self.assertEqual(
            self.chamadas_feitas(),
            [f"{self.raiz} -m ops_report executar --nivel-log DEBUG"],
        )

    def test_umask_077_e_data_em_0700(self):
        self.rodar()
        criado = self.raiz / "criado-pelo-python"
        self.assertEqual(stat.S_IMODE(criado.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.dados.stat().st_mode), 0o700)
        trava = self.dados / ".run.lock"
        self.assertEqual(stat.S_IMODE(trava.stat().st_mode), 0o600)

    def test_segunda_chamada_simultanea_sai_sem_executar(self):
        primeira = subprocess.Popen(  # nosec B603 B607
            ["bash", str(self.raiz / "scripts" / "run_daily.sh")],
            cwd=self.outra_pasta,
            env=self.ambiente(FALSO_DORMIR="3"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(primeira.wait, TEMPO_MAXIMO)
        prazo = time.monotonic() + TEMPO_MAXIMO
        while not self.chamadas_feitas() and time.monotonic() < prazo:
            time.sleep(0.05)
        segunda = self.rodar()
        self.assertEqual(segunda.returncode, 1)
        self.assertIn("outra execução", segunda.stderr)
        self.assertEqual(primeira.wait(TEMPO_MAXIMO), 0)
        self.assertEqual(len(self.chamadas_feitas()), 1)

    def test_trava_que_e_link_sai_sem_executar_nem_tocar_no_alvo(self):
        self.dados.mkdir(mode=0o700)
        alvo = self.base / "alvo.txt"
        alvo.write_text("original")
        (self.dados / ".run.lock").symlink_to(alvo)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("link", resultado.stderr)
        self.assertEqual(self.chamadas_feitas(), [])
        self.assertEqual(alvo.read_text(), "original")

    def test_data_que_e_link_sai_sem_executar(self):
        alvo = self.base / "alvo"
        alvo.mkdir()
        self.dados.symlink_to(alvo)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 1)
        self.assertEqual(self.chamadas_feitas(), [])
        self.assertEqual(list(alvo.iterdir()), [])

    def test_como_root_sai_sem_executar(self):
        falsos = self.base / "falsos"
        falsos.mkdir()
        id_falso = falsos / "id"
        id_falso.write_text("#!/usr/bin/env bash\necho 0\n")
        id_falso.chmod(0o700)
        resultado = self.rodar(PATH=f"{falsos}:{os.environ['PATH']}")
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("root", resultado.stderr)
        self.assertEqual(self.chamadas_feitas(), [])

    def test_script_usa_modo_estrito(self):
        self.assertIn("set -euo pipefail", SCRIPT.read_text())


class TesteLimpeza(BaseRunDaily):
    def criar(self, caminho: Path, antigo: bool = True, pasta: bool = True) -> Path:
        if pasta:
            caminho.mkdir(parents=True)
            (caminho / "relatorio.pdf").write_bytes(b"%PDF")
        else:
            caminho.parent.mkdir(parents=True, exist_ok=True)
            caminho.write_bytes(b"x")
        if antigo:
            os.utime(caminho, (ANTIGO, ANTIGO))
        return caminho

    def test_apaga_so_pastas_de_execucao_com_mais_de_30_dias(self):
        antiga = self.criar(self.saida / RUN_ANTIGO)
        recente = self.criar(self.saida / RUN_RECENTE, antigo=False)
        outro_nome = self.criar(self.saida / "guardar")
        arquivo = self.criar(self.saida / "20261101T060000Z-11111111", pasta=False)
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(antiga.exists())
        for mantido in (recente, outro_nome, arquivo):
            with self.subTest(mantido=mantido.name):
                self.assertTrue(mantido.exists())

    def test_link_com_nome_de_execucao_e_link_dentro_nao_sao_seguidos(self):
        fora = self.base / "fora"
        self.criar(fora, antigo=False)
        link = self.saida / "20261101T060000Z-22222222"
        self.saida.mkdir(parents=True)
        link.symlink_to(fora)
        os.utime(link, (ANTIGO, ANTIGO), follow_symlinks=False)
        antiga = self.criar(self.saida / RUN_ANTIGO)
        (antiga / "link-para-fora").symlink_to(fora)
        os.utime(antiga, (ANTIGO, ANTIGO))
        self.rodar()
        self.assertFalse(antiga.exists())
        self.assertTrue(link.is_symlink())
        self.assertEqual((fora / "relatorio.pdf").read_bytes(), b"%PDF")

    def test_variavel_vazia_aborta_sem_apagar_nada(self):
        antiga = self.criar(self.outra_pasta / RUN_ANTIGO)
        resultado = subprocess.run(  # nosec B603 B607
            [
                "bash",
                "-c",
                'source "$1"; limpar_saidas ""',
                "teste",
                str(self.raiz / "scripts" / "run_daily.sh"),
            ],
            cwd=self.outra_pasta,
            env=self.ambiente(),
            capture_output=True,
            text=True,
            timeout=TEMPO_MAXIMO,
            check=False,
        )
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn("vazia", resultado.stderr)
        self.assertTrue(antiga.exists())
        self.assertEqual(self.chamadas_feitas(), [])

    def test_saida_ausente_nao_muda_o_codigo_do_executar(self):
        resultado = self.rodar(FALSO_CODIGO="2")
        self.assertEqual(resultado.returncode, 2)


class TesteRotacaoLogCron(BaseRunDaily):
    def setUp(self):
        super().setUp()
        self.logs = self.dados / "logs"
        self.logs.mkdir(parents=True, mode=0o700)
        self.log = self.logs / "cron.log"
        self.girado = self.logs / "cron.log.1"

    def test_log_acima_do_limite_vira_cron_log_1(self):
        self.log.write_bytes(b"x" * (1024 * 1024 + 1))
        resultado = self.rodar()
        self.assertEqual(resultado.returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.girado.stat().st_size, 1024 * 1024 + 1)

    def test_log_pequeno_fica_intacto(self):
        self.log.write_text("linha\n")
        self.rodar()
        self.assertEqual(self.log.read_text(), "linha\n")
        self.assertFalse(self.girado.exists())

    def test_cron_log_1_que_e_link_e_trocado_sem_escrever_no_alvo(self):
        alvo = self.base / "alvo.txt"
        alvo.write_text("original")
        self.girado.symlink_to(alvo)
        self.log.write_bytes(b"x" * (1024 * 1024 + 1))
        self.rodar()
        self.assertEqual(alvo.read_text(), "original")
        self.assertFalse(self.girado.is_symlink())

    def test_cron_log_que_e_link_nao_gira_e_nao_muda_o_codigo(self):
        alvo = self.base / "alvo.txt"
        alvo.write_bytes(b"x" * (1024 * 1024 + 1))
        self.log.symlink_to(alvo)
        resultado = self.rodar(FALSO_CODIGO="2")
        self.assertEqual(resultado.returncode, 2)
        self.assertIn("rotação ignorada", resultado.stderr)
        self.assertTrue(self.log.is_symlink())
        self.assertFalse(self.girado.exists())


if __name__ == "__main__":
    unittest.main()

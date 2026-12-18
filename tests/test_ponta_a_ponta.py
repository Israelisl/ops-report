import importlib.util
import json
import os
import shutil
import signal
import socketserver
import stat
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ops_report import models

RAIZ = Path(__file__).resolve().parent.parent
TEMPO_MAXIMO = 120
CAMPOS_RESUMO = {"run_id", "inicio", "fim", "contagens", "status", "avisos", "health"}


class _ServidorSMTP(socketserver.StreamRequestHandler):
    """SMTP mínimo: aceita tudo e conta as mensagens recebidas."""

    def responder(self, texto: bytes) -> None:
        self.wfile.write(texto + b"\r\n")

    def handle(self):
        self.responder(b"220 teste")
        em_dados = False
        while linha := self.rfile.readline(100_000):
            if em_dados:
                if linha == b".\r\n":
                    em_dados = False
                    self.server.mensagens += 1
                    self.responder(b"250 recebida")
                continue
            comando = linha[:4].upper()
            if comando == b"DATA":
                em_dados = True
                self.responder(b"354 pode enviar")
            elif comando == b"QUIT":
                self.responder(b"221 fim")
                return
            else:
                self.responder(b"250 ok")


def iniciar_smtp(teste: unittest.TestCase) -> socketserver.ThreadingTCPServer:
    servidor = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _ServidorSMTP)
    servidor.daemon_threads = True
    servidor.mensagens = 0
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    teste.addCleanup(servidor.server_close)
    teste.addCleanup(servidor.shutdown)
    return servidor


class BasePontaAPonta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporaria = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporaria.cleanup)
        cls.modelos = Path(temporaria.name)
        for nome, argumentos in (
            ("limpos", ["--proporcao-erros", "0"]),
            ("com_erros", []),
        ):
            pasta = cls.modelos / nome
            pasta.mkdir()
            resultado = cls.rodar_em(pasta, "gerar", *argumentos)
            if resultado.returncode != 0:
                raise RuntimeError(resultado.stderr)

    @staticmethod
    def ambiente() -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(RAIZ),
            "LANG": "C.UTF-8",
        }

    @classmethod
    def rodar_em(cls, pasta: Path, *argumentos: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603
            [sys.executable, "-m", "ops_report", *argumentos],
            cwd=pasta,
            env=cls.ambiente(),
            capture_output=True,
            text=True,
            timeout=TEMPO_MAXIMO,
            check=False,
        )

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.smtp = iniciar_smtp(self)
        self.env = self.raiz / ".env"
        self.env.write_text(
            "SMTP_HOST=127.0.0.1\n"
            f"SMTP_PORTA={self.smtp.server_address[1]}\n"
            "SMTP_REMETENTE=ops@exemplo.test\n"
            "SMTP_DESTINATARIOS=equipe@exemplo.test\n"
            "HEALTH_CPU_MAX=100\n"
            "HEALTH_MEMORIA_MAX=100\n"
            "HEALTH_DISCO_LIVRE_MIN=0\n"
        )
        self.env.chmod(0o600)

    def usar_dados(self, conjunto: str) -> None:
        shutil.copytree(self.modelos / conjunto / "data", self.raiz / "data")

    def executar(self) -> subprocess.CompletedProcess:
        return self.rodar_em(self.raiz, "executar", "--env", str(self.env))

    def pastas_de_execucao(self) -> list[Path]:
        return sorted((self.raiz / "data" / "output").iterdir())

    def resumo(self, pasta: Path) -> dict:
        return json.loads((pasta / f"resumo-{pasta.name}.json").read_text())


class TesteCodigosDeSaida(BasePontaAPonta):
    def test_dados_limpos_retornam_0_e_enviam_o_email(self):
        self.usar_dados("limpos")
        resultado = self.executar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        (pasta,) = self.pastas_de_execucao()
        resumo = self.resumo(pasta)
        self.assertEqual(set(resumo), CAMPOS_RESUMO)
        self.assertEqual(resumo["run_id"], pasta.name)
        self.assertEqual(resumo["status"], models.STATUS_CONCLUIDO)
        self.assertEqual(resumo["avisos"], [])
        self.assertEqual(resumo["health"]["estado"], "ok")
        for campo in ("inicio", "fim"):
            self.assertRegex(resumo[campo], r"\A[0-9-]{10}T[0-9:]{8}Z\Z")
        self.assertEqual(self.smtp.mensagens, 1)

    def test_dados_com_erros_retornam_2(self):
        self.usar_dados("com_erros")
        resultado = self.executar()
        self.assertEqual(resultado.returncode, 2, resultado.stderr)
        (pasta,) = self.pastas_de_execucao()
        resumo = self.resumo(pasta)
        self.assertEqual(resumo["status"], models.STATUS_REJEICOES)
        self.assertGreater(resumo["contagens"]["rejeitadas"], 0)

    def test_entrada_inexistente_retorna_1(self):
        resultado = self.executar()
        self.assertEqual(resultado.returncode, 1)
        self.assertIn("CSV", resultado.stderr)
        self.assertNotIn("Traceback", resultado.stderr)
        self.assertEqual(self.smtp.mensagens, 0)

    def test_pdf_json_e_log_gerados_em_0600(self):
        self.usar_dados("limpos")
        self.executar()
        (pasta,) = self.pastas_de_execucao()
        (pdf,) = pasta.glob("relatorio-*.pdf")
        arquivos = (pdf, pasta / f"resumo-{pasta.name}.json")
        log = self.raiz / "data" / "logs" / "ops-report.log"
        for arquivo in (*arquivos, log):
            with self.subTest(arquivo=arquivo.name):
                self.assertEqual(stat.S_IMODE(arquivo.stat().st_mode), 0o600)
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))

    def test_log_em_arquivo_tem_o_run_id_em_toda_linha(self):
        self.usar_dados("com_erros")
        self.executar()
        (pasta,) = self.pastas_de_execucao()
        linhas = (self.raiz / "data" / "logs" / "ops-report.log").read_text()
        self.assertTrue(linhas)
        for linha in linhas.splitlines():
            self.assertIn(f"run_id={pasta.name}", linha)


class TesteProcessoMorto(BasePontaAPonta):
    def test_execucao_morta_no_meio_nao_prende_a_seguinte(self):
        self.usar_dados("limpos")
        saida = self.raiz / "data" / "output"
        processo = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", "ops_report", "executar", "--env", str(self.env)],
            cwd=self.raiz,
            env=self.ambiente(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        prazo = time.monotonic() + 30
        while not (saida.exists() and any(saida.iterdir())):
            if time.monotonic() > prazo or processo.poll() is not None:
                break
            time.sleep(0.05)
        processo.send_signal(signal.SIGKILL)
        processo.wait(timeout=TEMPO_MAXIMO)
        (morta,) = self.pastas_de_execucao()
        (morta / "relatorio-sobra.pdf.0badcafe.tmp").write_bytes(b"%PDF pela metade")
        resultado = self.executar()
        self.assertIn(resultado.returncode, (0, 2), resultado.stderr)
        nova = [p for p in self.pastas_de_execucao() if p != morta]
        self.assertEqual(len(nova), 1)
        self.assertIn(self.resumo(nova[0])["status"], models.STATUS_EXECUCAO)


class TesteExecucaoSimultanea(BasePontaAPonta):
    def test_duas_execucoes_ao_mesmo_tempo_a_segunda_sai_com_1(self):
        self.usar_dados("com_erros")
        saida = self.raiz / "data" / "output"
        primeira = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", "ops_report", "executar", "--env", str(self.env)],
            cwd=self.raiz,
            env=self.ambiente(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(primeira.wait, TEMPO_MAXIMO)
        prazo = time.monotonic() + 30
        while not (saida.exists() and any(saida.iterdir())):
            if time.monotonic() > prazo or primeira.poll() is not None:
                break
            time.sleep(0.05)
        segunda = self.executar()
        self.assertEqual(segunda.returncode, 1)
        self.assertIn("outra execução", segunda.stderr)
        self.assertEqual(primeira.wait(TEMPO_MAXIMO), 2)
        self.assertEqual(len(self.pastas_de_execucao()), 1)
        log = (self.raiz / "data" / "logs" / "ops-report.log").read_text()
        run_id = self.pastas_de_execucao()[0].name
        for linha in log.splitlines():
            self.assertIn(f"run_id={run_id}", linha)


@unittest.skipUnless(importlib.util.find_spec("bandit"), "bandit não instalado")
class TesteSemShell(unittest.TestCase):
    def test_bandit_nao_acusa_shell_no_pacote(self):
        resultado = subprocess.run(  # nosec B603
            [
                sys.executable,
                "-m",
                "bandit",
                "-r",
                str(RAIZ / "ops_report"),
                "-t",
                "B602,B604",
                "-f",
                "json",
                "-q",
            ],
            capture_output=True,
            text=True,
            timeout=TEMPO_MAXIMO,
            check=False,
        )
        self.assertEqual(json.loads(resultado.stdout)["results"], [])


if __name__ == "__main__":
    unittest.main()

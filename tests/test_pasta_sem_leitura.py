"""Pasta sem permissão de leitura no caminho vira aviso ou falha técnica.

abrir_pasta abre cada parte com O_RDONLY, que exige leitura. Nenhum ponto de
entrada pode deixar escapar o PermissionError cru nem citar a pasta.
"""

import contextlib
import io
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from PIL import Image

from ops_report import (
    cli,
    config,
    generator,
    health,
    images,
    logs,
    mailer,
    report_pdf,
)
from ops_report.validation import ArquivoInvalido, validar_csv
from tests.test_health import LIMITES
from tests.test_mailer import LOCAL
from tests.test_report_pdf import preparar

MARCA = "XSEMLEITURAX"


@unittest.skipIf(os.geteuid() == 0, "root ignora a permissão de leitura")
class TestePastaSemLeitura(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sem = self.raiz / MARCA
        self.sem.mkdir()
        for nome in ("a.txt", "a.jpg", "r.pdf", ".env", "estado.json"):
            (self.sem / nome).write_bytes(b"x")
            os.chmod(self.sem / nome, 0o600)
        Image.new("RGB", (10, 10)).save(self.sem / "a.jpg", "JPEG")
        os.chmod(self.sem, 0o300)
        self.addCleanup(os.chmod, self.sem, 0o700)

    def assertSemMarca(self, *textos: str) -> None:
        for texto in textos:
            self.assertNotIn(MARCA, texto)

    def test_env_vira_configuracao_invalida(self):
        with self.assertRaises(config.ConfigInvalida) as erro:
            config.carregar_smtp(self.sem / ".env")
        self.assertSemMarca(str(erro.exception))

    def test_csv_vira_arquivo_invalido(self):
        with self.assertRaises(ArquivoInvalido) as erro:
            validar_csv(self.sem / "a.txt", date(2026, 12, 18))
        self.assertEqual(str(erro.exception), "CSV ilegível: PermissionError")

    def test_log_vira_falha_no_resumo(self):
        with self.assertLogs("ops_report.logs", "ERROR") as registro:
            falha = logs.analisar_log(self.sem / "a.txt")["falha"]
        self.assertEqual(falha, "arquivo de log ilegível: PermissionError")
        self.assertSemMarca(*registro.output)

    def test_anexo_do_mailer_vira_aviso(self):
        with self.assertLogs("ops_report.mailer", "WARNING") as registro:
            self.assertFalse(
                mailer.enviar_relatorio(LOCAL, self.sem / "r.pdf", "a", "b")
            )
        self.assertSemMarca(*registro.output)

    def test_estado_do_health_vira_aviso_ao_ler_e_ao_gravar(self):
        with self.assertLogs("ops_report.health", "WARNING") as registro:
            self.assertIsNone(health._ler_estado(self.sem / "estado.json", 0.0))
            health._gravar_estado(self.sem / "novo.json", ("cpu",), 0.0)
        self.assertEqual(len(registro.output), 2)
        self.assertSemMarca(*registro.output)

    def test_disco_do_health_vira_falha(self):
        falso = mock.Mock()
        falso.cpu_percent.return_value = 1.0
        falso.virtual_memory.return_value.percent = 1.0
        with (
            mock.patch.object(health, "DISCO", self.sem / "data"),
            mock.patch("ops_report.health.psutil", falso),
            self.assertLogs("ops_report.health", "WARNING") as registro,
        ):
            saude = health.medir(LIMITES)
        self.assertEqual(saude.estado, "falha")
        falso.disk_usage.assert_not_called()
        self.assertSemMarca(*registro.output)

    def test_foto_na_origem_vira_rejeicao(self):
        with self.assertLogs("ops_report.images", "WARNING") as registro:
            resultado = images.processar_imagens(self.sem, ["a.jpg"], self.raiz / "s")
        self.assertEqual([r.nome for r in resultado.rejeicoes], ["a.jpg"])
        self.assertSemMarca(*(r.motivo for r in resultado.rejeicoes), *registro.output)

    def test_saida_das_imagens_vira_erro_constante(self):
        origem = self.raiz / "origem"
        origem.mkdir()
        with self.assertRaises(ValueError) as erro:
            images.processar_imagens(origem, ["a.jpg"], self.sem / "saida")
        self.assertEqual(
            str(erro.exception), "a pasta de saída não pôde ser aberta: PermissionError"
        )

    def test_pasta_do_pdf_vira_erro_constante(self):
        with self.assertRaises(ValueError) as erro:
            report_pdf.gerar_pdf(preparar(), self.sem)
        self.assertEqual(
            str(erro.exception),
            "pasta de relatórios não pôde ser aberta: PermissionError",
        )

    def test_miniatura_do_pdf_vira_aviso(self):
        with self.assertLogs("ops_report.report_pdf", "WARNING") as registro:
            self.assertIsNone(report_pdf._miniatura("a.jpg", self.sem / "a.jpg"))
        self.assertSemMarca(*registro.output)

    def test_gerador_vira_erro_constante_e_main_sai_com_1(self):
        with self.assertRaises(ValueError) as erro:
            generator.gerar(self.sem / "input")
        self.assertEqual(
            str(erro.exception),
            "a pasta de dados não pôde ser aberta: PermissionError",
        )
        saida = io.StringIO()
        atual = os.getcwd()
        self.addCleanup(os.chdir, atual)
        os.chdir(self.raiz)
        os.chmod(self.sem, 0o700)
        os.mkdir("data", 0o300)
        self.addCleanup(os.chmod, self.raiz / "data", 0o700)
        with contextlib.redirect_stderr(saida), contextlib.redirect_stdout(saida):
            self.assertEqual(cli.main(["gerar"]), 1)
        self.assertIn("PermissionError", saida.getvalue())
        self.assertNotIn("Traceback", saida.getvalue())


if __name__ == "__main__":
    unittest.main()

import logging
import re
import stat
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from ops_report import cli, images, validation
from ops_report.arquivos import ArquivoRecusado
from ops_report.validation import COLUNAS
from tests.apoio import umask

RUN = "20261218T060000Z-ab12cd34"
INICIO_DE_LINHA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z ")
LINHA_VALIDA = (
    "1,2026-12-01,ABC1D23,Ana Souza,Santos,Osasco,123456789,10.00,5.00,pendente,"
)


def escrever_csv(pasta: Path, *linhas: str) -> Path:
    caminho = pasta / "entregas.csv"
    caminho.write_text(",".join(COLUNAS) + "\n" + "".join(linhas), encoding="utf-8")
    return caminho


class BaseLog(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.dados = self.raiz / "data"
        self.arquivo = self.dados / "logs" / cli.ARQUIVO_LOG
        self.console = self.raiz / "console.txt"

    def registrar(self, nivel: str = "INFO"):
        self.saida = self.console.open("w", encoding="utf-8")
        self.addCleanup(self.saida.close)
        return mock.patch.object(cli.sys, "stderr", self.saida), cli.registrar_execucao(
            RUN, nivel, self.dados
        )

    def linhas(self, caminho: Path) -> list[str]:
        return caminho.read_text(encoding="utf-8").splitlines()


class TesteRunIdEmTodaLinha(BaseLog):
    def test_arquivo_e_console_levam_o_run_id_e_o_horario_utc(self):
        console, registro = self.registrar()
        with console, registro:
            logging.getLogger("ops_report.health").info("medido")
            logging.getLogger("ops_report.mailer").warning("sem envio")
        self.saida.flush()
        agora = datetime.now(UTC)
        for caminho in (self.arquivo, self.console):
            with self.subTest(caminho=caminho.name):
                linhas = self.linhas(caminho)
                self.assertEqual(len(linhas), 2)
                for linha in linhas:
                    self.assertRegex(linha, INICIO_DE_LINHA)
                    self.assertIn(f"run_id={RUN}", linha)
                    horario = datetime.strptime(linha[:20], "%Y-%m-%dT%H:%M:%SZ")
                    diferenca = agora - horario.replace(tzinfo=UTC)
                    self.assertLess(abs(diferenca.total_seconds()), 5)

    def test_rejeicao_e_excecao_inesperada_da_validacao_levam_o_run_id(self):
        csv = escrever_csv(self.raiz, "x\n", LINHA_VALIDA + "\n")
        console, registro = self.registrar()
        with (
            console,
            registro,
            mock.patch.object(validation, "MAX_LINHAS_LOG", 1),
            mock.patch.object(
                validation,
                "validar_linha",
                side_effect=[
                    (None, [validation.Rejeicao(2, "linha", "x", "motivo")]),
                    RuntimeError("x"),
                ],
            ),
            self.assertLogs("ops_report.validation", "WARNING") as capturado,
        ):
            validation.validar_csv(csv)
        self.assertEqual(len(capturado.records), 2)
        self.assertIn("rejeitada", capturado.records[0].getMessage())
        self.assertIn("sem linha própria", capturado.records[1].getMessage())
        for registro_log in capturado.records:
            self.assertEqual(registro_log.run_id, RUN)

    def test_excecao_inesperada_da_validacao_registra_so_o_tipo_com_run_id(self):
        csv = escrever_csv(self.raiz, LINHA_VALIDA + "\n")
        console, registro = self.registrar()
        with (
            console,
            registro,
            mock.patch.object(
                validation, "validar_linha", side_effect=RuntimeError("segredo")
            ),
            self.assertLogs("ops_report.validation", "ERROR") as capturado,
        ):
            validation.validar_csv(csv)
        (registro_log,) = capturado.records
        self.assertEqual(registro_log.run_id, RUN)
        self.assertIn("RuntimeError", registro_log.getMessage())
        self.assertNotIn("segredo", registro_log.getMessage())

    def test_rejeicao_excecao_e_teto_das_imagens_levam_o_run_id(self):
        origem = self.raiz / "imagens"
        origem.mkdir()
        console, registro = self.registrar()
        with (
            console,
            registro,
            mock.patch.object(images, "MAX_LINHAS_LOG", 2),
            mock.patch.object(
                images,
                "_processar",
                side_effect=[
                    images.ImagemInvalida("nome inválido"),
                    RuntimeError("segredo"),
                    images.ImagemInvalida("nome inválido"),
                ],
            ),
            self.assertLogs("ops_report.images", "WARNING") as capturado,
        ):
            images.processar_imagens(origem, ["a", "b.jpg", "c"], self.raiz / "saida")
        mensagens = [r.getMessage() for r in capturado.records]
        self.assertEqual(len(mensagens), 3)
        self.assertIn("RuntimeError", mensagens[1])
        self.assertNotIn("segredo", mensagens[1])
        self.assertIn("sem linha própria", mensagens[2])
        for registro_log in capturado.records:
            self.assertEqual(registro_log.run_id, RUN)

    def test_valor_do_csv_com_quebra_de_linha_fica_escapado_numa_linha_so(self):
        linha = LINHA_VALIDA.replace("Ana Souza", '"Ana\nERROR falso"')
        csv = escrever_csv(self.raiz, linha + "\n")
        console, registro = self.registrar()
        with console, registro:
            validation.validar_csv(csv)
        linhas = self.linhas(self.arquivo)
        (rejeicao,) = [linha for linha in linhas if "ERROR falso" in linha]
        self.assertIn("Ana\\\\u000aERROR falso", rejeicao)
        for linha_log in linhas:
            self.assertRegex(linha_log, INICIO_DE_LINHA)
            self.assertIn(f"run_id={RUN}", linha_log)


class TesteArquivoDeLog(BaseLog):
    def test_log_e_rotacionados_em_0600_mesmo_com_umask_zero(self):
        console, registro = self.registrar()
        with (
            umask(0),
            mock.patch.object(cli, "MAX_BYTES_ARQUIVO_LOG", 300),
            console,
            registro,
        ):
            for numero in range(20):
                logging.getLogger("ops_report.cli").info("linha %d", numero)
        rotacionado = self.arquivo.with_name(cli.ARQUIVO_LOG + ".1")
        self.assertTrue(rotacionado.exists())
        for caminho in (self.arquivo, rotacionado):
            with self.subTest(caminho=caminho.name):
                self.assertEqual(stat.S_IMODE(caminho.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.dados.stat().st_mode), 0o700)

    def test_nivel_configuravel_filtra_as_linhas(self):
        console, registro = self.registrar("WARNING")
        with console, registro:
            logging.getLogger("ops_report.cli").info("informativo")
            logging.getLogger("ops_report.cli").warning("aviso")
        (linha,) = self.linhas(self.arquivo)
        self.assertIn("aviso", linha)

    def test_pasta_de_logs_que_e_link_e_recusada_sem_criar_nada_no_alvo(self):
        alvo = self.raiz / "alvo"
        alvo.mkdir()
        self.dados.mkdir()
        (self.dados / "logs").symlink_to(alvo)
        console, registro = self.registrar()
        with console, self.assertRaises(ArquivoRecusado), registro:
            pass
        self.assertEqual(list(alvo.iterdir()), [])

    def test_run_id_fora_do_padrao_e_recusado(self):
        with (
            self.assertRaises(ValueError),
            cli.registrar_execucao("../x", "INFO", self.dados),
        ):
            pass

    def test_ao_sair_restaura_fabrica_e_handlers(self):
        fabrica = logging.getLogRecordFactory()
        pacote = logging.getLogger("ops_report")
        handlers, nivel = list(pacote.handlers), pacote.level
        console, registro = self.registrar()
        with console, registro:
            pass
        self.assertIs(logging.getLogRecordFactory(), fabrica)
        self.assertEqual(pacote.handlers, handlers)
        self.assertEqual(pacote.level, nivel)
        registro_log = logging.makeLogRecord({"msg": "x"})
        self.assertFalse(hasattr(registro_log, "run_id"))


if __name__ == "__main__":
    unittest.main()

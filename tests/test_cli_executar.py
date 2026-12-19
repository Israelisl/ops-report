import contextlib
import fcntl
import io
import json
import logging
import os
import re
import secrets
import socket
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests
from werkzeug.serving import make_server

from ops_report import arquivos as cli_arquivos
from ops_report import api_client, cli, generator, health, mailer, models
from ops_report.config import ConfigAPI
from ops_report.web.app import create_app
from ops_report.web.relatorio import validar_relatorio

SENHA = "senha-de-teste-que-nao-pode-vazar"
ENV_LOCAL = (
    "SMTP_HOST=localhost\n"
    "SMTP_PORTA=1025\n"
    "SMTP_REMETENTE=ops@exemplo.test\n"
    "SMTP_DESTINATARIOS=equipe@exemplo.test\n"
)
ENV_COM_SENHA = (
    "SMTP_HOST=smtp.exemplo.test\n"
    "SMTP_PORTA=587\n"
    "SMTP_REMETENTE=ops@exemplo.test\n"
    "SMTP_DESTINATARIOS=equipe@exemplo.test\n"
    "SMTP_USUARIO=ops\n"
    f"SMTP_SENHA={SENHA}\n"
)
SAUDE_OK = health.Saude("ok", 10.0, 20.0, 60.0, ())
ENVIAR_DE_VERDADE = api_client.enviar_relatorio
# Sorteado a cada execução: nenhum token com cara de real fica versionado.
TOKEN_API = secrets.token_urlsafe(32)


class BaseExecutar(unittest.TestCase):
    """Roda executar dentro do processo, com e-mail e health check simulados."""

    @classmethod
    def setUpClass(cls):
        temporaria = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporaria.cleanup)
        cls.modelos = Path(temporaria.name)
        generator.gerar(cls.modelos / "limpos" / "input", proporcao_erros=0.0)
        generator.gerar(cls.modelos / "com_erros" / "input")

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.dados = self.raiz / "data"
        self.env = self.raiz / ".env"
        self.escrever_env(ENV_LOCAL)
        self.enviar = self.patch(cli, "enviar_relatorio", return_value=True)
        self.verificar = self.patch(cli.health, "verificar", return_value=SAUDE_OK)
        self.registrar = self.patch(api_client, "enviar_relatorio", return_value=True)

    def patch(self, alvo, nome, **opcoes):
        remendo = mock.patch.object(alvo, nome, **opcoes)
        self.addCleanup(remendo.stop)
        return remendo.start()

    def escrever_env(self, texto: str) -> None:
        self.env.write_text(texto)
        self.env.chmod(0o600)

    def usar_dados(self, conjunto: str) -> None:
        self.dados.mkdir(mode=0o700)
        origem = self.modelos / conjunto / "input"
        destino = self.dados / "input"
        destino.mkdir()
        (destino / "imagens").mkdir()
        for arquivo in origem.rglob("*"):
            if arquivo.is_file():
                alvo = destino / arquivo.relative_to(origem)
                alvo.write_bytes(arquivo.read_bytes())

    def executar(self, *argv: str) -> tuple[int, str]:
        saida = io.StringIO()
        with (
            mock.patch.object(cli, "DADOS", self.dados),
            contextlib.redirect_stderr(saida),
            contextlib.redirect_stdout(saida),
            mock.patch.object(cli.sys, "stderr", saida),
        ):
            codigo = cli.main(["executar", "--env", str(self.env), *argv])
        return codigo, saida.getvalue()

    def pasta_execucao(self) -> Path:
        (pasta,) = (self.dados / "output").iterdir()
        return pasta

    def resumo(self) -> dict:
        pasta = self.pasta_execucao()
        return json.loads((pasta / f"resumo-{pasta.name}.json").read_text())


class TesteCodigosDeSaida(BaseExecutar):
    def test_dados_limpos_saem_com_0_e_resumo_concluido(self):
        self.usar_dados("limpos")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        resumo = self.resumo()
        self.assertEqual(resumo["status"], models.STATUS_CONCLUIDO)
        self.assertEqual(resumo["avisos"], [])
        self.assertEqual(resumo["contagens"]["entregas"], generator.QTD_ENTREGAS)
        self.assertEqual(resumo["contagens"]["rejeitadas"], 0)
        self.assertGreater(resumo["contagens"]["fotos_processadas"], 0)
        self.assertEqual(resumo["health"]["estado"], "ok")
        self.enviar.assert_called_once()

    def test_dados_com_erros_saem_com_2(self):
        self.usar_dados("com_erros")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 2)
        resumo = self.resumo()
        self.assertEqual(resumo["status"], models.STATUS_REJEICOES)
        self.assertGreater(resumo["contagens"]["rejeitadas"], 0)

    def test_foto_recusada_conta_como_rejeicao(self):
        self.usar_dados("limpos")
        for foto in (self.dados / "input" / "imagens").iterdir():
            foto.write_bytes(b"nao e imagem")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 2)
        self.assertGreater(self.resumo()["contagens"]["fotos_rejeitadas"], 0)

    def test_entrada_inexistente_sai_com_1_e_resumo_de_falha(self):
        codigo, texto = self.executar()
        self.assertEqual(codigo, 1)
        self.assertEqual(self.resumo()["status"], models.STATUS_FALHA)
        self.assertIn("CSV", texto)
        self.enviar.assert_not_called()

    def test_configuracao_invalida_sai_com_1_sem_medir_nem_enviar(self):
        self.usar_dados("limpos")
        self.escrever_env("SMTP_HOST=localhost\n")
        codigo, texto = self.executar()
        self.assertEqual(codigo, 1)
        self.assertIn("configuração inválida", texto)
        self.assertEqual(self.resumo()["status"], models.STATUS_FALHA)
        self.verificar.assert_not_called()
        self.enviar.assert_not_called()

    def test_env_com_permissao_aberta_sai_com_1(self):
        self.usar_dados("limpos")
        self.env.chmod(0o644)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)

    def test_argumento_invalido_sai_com_1_e_ajuda_com_0(self):
        for argv, esperado in (
            (["--run-id", "20261218T060000Z-ab12cd34"], 1),
            (["--nivel-log", "TRACE"], 1),
            (["--help"], 0),
        ):
            with self.subTest(argv=argv):
                codigo, texto = self.executar(*argv)
                self.assertEqual(codigo, esperado)
                self.assertIn("usage", texto)
        self.assertFalse(self.dados.exists())

    def test_sem_subcomando_sai_com_1(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main([]), 1)


class TesteAvisos(BaseExecutar):
    def test_email_que_falha_vira_aviso_e_nao_muda_o_codigo(self):
        self.usar_dados("limpos")
        self.enviar.return_value = False
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        resumo = self.resumo()
        self.assertEqual(resumo["status"], models.STATUS_AVISOS)
        self.assertEqual(resumo["avisos"], [cli.AVISO_EMAIL])

    def test_health_com_falha_do_psutil_vira_aviso(self):
        self.usar_dados("limpos")
        self.verificar.return_value = health.Saude(
            "falha", 0.0, 0.0, 0.0, (), falha=health.MOTIVO_FALHA_MEDICAO
        )
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        resumo = self.resumo()
        self.assertEqual(resumo["avisos"], [cli.AVISO_HEALTH])
        self.assertEqual(resumo["health"]["estado"], "falha")

    def test_alerta_de_saude_nao_enviado_vira_aviso(self):
        self.usar_dados("limpos")
        self.verificar.return_value = health.Saude(
            "alerta", 95.0, 20.0, 60.0, ("cpu",), alerta_nao_enviado=True
        )
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        resumo = self.resumo()
        self.assertEqual(resumo["avisos"], [cli.AVISO_ALERTA_SAUDE])
        self.assertEqual(resumo["status"], models.STATUS_AVISOS)
        self.assertTrue(resumo["health"]["alerta_nao_enviado"])

    def test_alerta_de_saude_enviado_nao_vira_aviso(self):
        self.usar_dados("limpos")
        self.verificar.return_value = health.Saude("alerta", 95.0, 20.0, 60.0, ("cpu",))
        self.executar()
        self.assertEqual(self.resumo()["avisos"], [])

    def test_excecao_no_health_vira_aviso_sem_o_texto_do_erro(self):
        self.usar_dados("limpos")
        self.verificar.side_effect = RuntimeError("detalhe interno")
        with self.assertLogs("ops_report.cli", "WARNING") as capturado:
            codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.resumo()["avisos"], [cli.AVISO_HEALTH])
        self.assertIsNone(self.resumo()["health"])
        self.assertNotIn("detalhe interno", "\n".join(capturado.output))

    def test_nao_repassa_o_codigo_2_do_main_do_mailer_nem_do_health(self):
        self.usar_dados("limpos")
        mailer_main = self.patch(mailer, "main", return_value=2)
        health_main = self.patch(health, "main", return_value=2)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        mailer_main.assert_not_called()
        health_main.assert_not_called()

    def test_log_ausente_vira_aviso(self):
        self.usar_dados("limpos")
        (self.dados / "input" / "operacoes.log").unlink()
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.resumo()["avisos"], [cli.AVISO_LOG])

    def test_pdf_que_falha_vira_aviso_e_o_email_nao_sai(self):
        self.usar_dados("limpos")
        self.patch(cli, "gerar_pdf", side_effect=ValueError("x"))
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.resumo()["avisos"], [cli.AVISO_PDF, cli.AVISO_EMAIL])
        self.enviar.assert_not_called()

    def test_imagens_com_pasta_recusada_viram_aviso(self):
        self.usar_dados("limpos")
        self.patch(cli, "processar_imagens", side_effect=ValueError("x"))
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.resumo()["avisos"], [cli.AVISO_IMAGENS])


class TesteEnvioParaApi(BaseExecutar):
    def relatorio_enviado(self) -> dict:
        self.registrar.assert_called_once()
        config, relatorio = self.registrar.call_args.args
        self.assertEqual(config.token, TOKEN_API)
        return relatorio

    def test_sem_api_token_nao_envia_nem_avisa(self):
        self.usar_dados("limpos")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.registrar.assert_not_called()
        self.assertEqual(self.resumo()["avisos"], [])

    def test_envia_resumo_e_rejeicoes_que_a_api_aceita(self):
        self.escrever_env(ENV_LOCAL + f"API_TOKEN={TOKEN_API}\n")
        self.usar_dados("com_erros")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 2)
        relatorio = self.relatorio_enviado()
        resumo = self.resumo()
        self.assertEqual(relatorio["run_id"], resumo["run_id"])
        self.assertEqual(relatorio["arquivo"], "entregas.csv")
        self.assertEqual(relatorio["contagens"], resumo["contagens"])
        self.assertEqual(relatorio["status"], models.STATUS_REJEICOES)
        self.assertGreater(len(relatorio["rejeicoes"]), 0)
        self.assertLessEqual(len(relatorio["rejeicoes"]), api_client.MAX_REJEICOES)
        validar_relatorio(json.loads(api_client.codificar(relatorio)))

    def test_api_que_recusa_ou_esta_fora_vira_aviso_sem_mudar_o_codigo(self):
        self.escrever_env(ENV_LOCAL + f"API_TOKEN={TOKEN_API}\n")
        self.usar_dados("limpos")
        self.registrar.return_value = False
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        resumo = self.resumo()
        self.assertEqual(resumo["avisos"], [cli.AVISO_API])
        self.assertEqual(resumo["status"], models.STATUS_AVISOS)

    def test_falha_de_csv_tambem_e_registrada(self):
        self.escrever_env(ENV_LOCAL + f"API_TOKEN={TOKEN_API}\n")
        self.dados.mkdir(mode=0o700)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)
        relatorio = self.relatorio_enviado()
        self.assertEqual(relatorio["status"], models.STATUS_FALHA)
        self.assertEqual(relatorio["rejeicoes"], [])

    def test_api_url_invalida_sai_com_1_sem_medir_nem_enviar(self):
        self.escrever_env(
            ENV_LOCAL + f"API_TOKEN={TOKEN_API}\nAPI_URL=http://api.exemplo.test\n"
        )
        self.usar_dados("limpos")
        codigo, saida = self.executar()
        self.assertEqual(codigo, 1)
        self.assertIn("API_URL inválida", saida)
        self.assertNotIn(TOKEN_API, saida)
        self.verificar.assert_not_called()
        self.registrar.assert_not_called()


class TesteExecucaoApareceNaApi(BaseExecutar):
    """CLI e API de verdade, por HTTP numa porta livre do loopback."""

    @staticmethod
    def porta_livre() -> int:
        with socket.socket() as livre:
            livre.bind(("127.0.0.1", 0))
            return livre.getsockname()[1]

    def subir_api(self) -> int:
        porta = self.porta_livre()
        config = ConfigAPI(
            token=TOKEN_API, banco=self.raiz / "api" / "ops.db", porta=porta
        )
        servidor = make_server("127.0.0.1", porta, create_app(config))
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        return porta

    def test_execucao_da_cli_aparece_no_get_v1_reports(self):
        porta = self.subir_api()
        self.registrar.side_effect = ENVIAR_DE_VERDADE
        self.escrever_env(
            ENV_LOCAL + f"API_TOKEN={TOKEN_API}\nAPI_URL=http://127.0.0.1:{porta}\n"
        )
        self.usar_dados("com_erros")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 2)
        resumo = self.resumo()
        self.assertEqual(resumo["avisos"], [])
        resposta = requests.get(
            f"http://127.0.0.1:{porta}/v1/reports",
            headers={"Authorization": f"Bearer {TOKEN_API}"},
            timeout=(3, 10),
            allow_redirects=False,
        )
        self.assertEqual(resposta.status_code, 200)
        (execucao,) = resposta.json()["execucoes"]
        self.assertEqual(execucao["run_id"], resumo["run_id"])
        self.assertEqual(execucao["contagens"], resumo["contagens"])
        self.assertGreater(execucao["rejeicoes_registradas"], 0)

    def test_api_fora_do_ar_vira_aviso_de_verdade(self):
        porta = self.porta_livre()
        self.registrar.side_effect = ENVIAR_DE_VERDADE
        self.escrever_env(
            ENV_LOCAL + f"API_TOKEN={TOKEN_API}\nAPI_URL=http://127.0.0.1:{porta}\n"
        )
        self.usar_dados("limpos")
        codigo, _ = self.executar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.resumo()["avisos"], [cli.AVISO_API])


class TesteSaida(BaseExecutar):
    def test_saida_fica_na_pasta_do_run_id_com_pdf_e_resumo_em_0600(self):
        self.usar_dados("limpos")
        self.executar()
        pasta = self.pasta_execucao()
        self.assertTrue(models.RUN_ID.fullmatch(pasta.name))
        self.assertEqual(self.resumo()["run_id"], pasta.name)
        (pdf,) = pasta.glob("relatorio-*.pdf")
        resumo = pasta / f"resumo-{pasta.name}.json"
        for arquivo in (pdf, resumo):
            with self.subTest(arquivo=arquivo.name):
                self.assertEqual(stat.S_IMODE(arquivo.stat().st_mode), 0o600)
        self.assertTrue(any((pasta / "imagens" / "miniaturas").iterdir()))
        self.assertEqual(self.enviar.call_args.args[1], pdf)

    def test_run_id_novo_a_cada_execucao(self):
        self.usar_dados("limpos")
        self.executar()
        self.executar()
        self.assertEqual(len(list((self.dados / "output").iterdir())), 2)

    def test_pasta_de_saida_que_e_link_sai_com_1_sem_gravar_no_alvo(self):
        self.usar_dados("limpos")
        alvo = self.raiz / "alvo"
        alvo.mkdir()
        (self.dados / "output").symlink_to(alvo)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)
        self.assertEqual(list(alvo.iterdir()), [])

    def test_resumo_que_nao_grava_sai_com_1(self):
        self.usar_dados("limpos")
        self.patch(cli, "gravar_resumo", side_effect=OSError("disco cheio"))
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)

    def test_log_tem_o_run_id_e_nunca_a_senha(self):
        self.usar_dados("limpos")
        self.escrever_env(ENV_COM_SENHA)
        codigo, texto = self.executar("--nivel-log", "DEBUG")
        self.assertEqual(codigo, 0)
        run_id = self.pasta_execucao().name
        log = (self.dados / "logs" / cli.ARQUIVO_LOG).read_text()
        for linha in log.splitlines():
            self.assertIn(f"run_id={run_id}", linha)
        for conteudo in (log, texto, json.dumps(self.resumo())):
            self.assertNotIn(SENHA, conteudo)

    def test_executar_restaura_o_logging(self):
        self.usar_dados("limpos")
        handlers = list(logging.getLogger("ops_report").handlers)
        self.executar()
        self.assertEqual(logging.getLogger("ops_report").handlers, handlers)


class TesteLinhaFinal(BaseExecutar):
    FINAL = r"\Aexecução terminada: status (\w+), ([0-9]+) aviso\(s\)\Z"

    def ultima_linha(self) -> tuple[str, int]:
        with self.assertLogs("ops_report.cli", "INFO") as capturado:
            self.executar()
        mensagem = capturado.records[-1].getMessage()
        self.assertRegex(mensagem, self.FINAL)
        status, avisos = re.fullmatch(self.FINAL, mensagem).groups()
        return status, int(avisos)

    def test_ultima_linha_tem_status_e_quantidade_de_avisos(self):
        self.usar_dados("limpos")
        self.enviar.return_value = False
        self.assertEqual(self.ultima_linha(), (models.STATUS_AVISOS, 1))

    def test_ultima_linha_tambem_na_falha_de_configuracao(self):
        self.usar_dados("limpos")
        self.escrever_env("SMTP_HOST=localhost\n")
        self.assertEqual(self.ultima_linha(), (models.STATUS_FALHA, 0))

    def test_ultima_linha_tambem_com_pasta_de_saida_recusada(self):
        self.usar_dados("limpos")
        (self.dados / "output").symlink_to(self.raiz)
        self.assertEqual(self.ultima_linha(), (models.STATUS_FALHA, 0))

    def test_ultima_linha_com_resumo_nao_gravado_diz_falha(self):
        self.usar_dados("limpos")
        self.patch(cli, "gravar_resumo", side_effect=OSError("disco cheio"))
        self.assertEqual(self.ultima_linha(), (models.STATUS_FALHA, 0))


class TesteExecucaoSimultanea(BaseExecutar):
    def ocupar_trava(self) -> None:
        descritor = os.open(
            self.dados / cli.ARQUIVO_TRAVA, os.O_RDWR | os.O_CREAT, 0o600
        )
        self.addCleanup(os.close, descritor)
        fcntl.flock(descritor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_segunda_execucao_sai_com_1_sem_log_nem_saida(self):
        self.usar_dados("limpos")
        self.ocupar_trava()
        codigo, texto = self.executar()
        self.assertEqual(codigo, 1)
        self.assertIn("outra execução", texto)
        self.assertFalse((self.dados / "output").exists())
        self.assertFalse((self.dados / "logs").exists())
        self.verificar.assert_not_called()

    def test_trava_liberada_no_fim_permite_a_execucao_seguinte(self):
        self.usar_dados("limpos")
        self.assertEqual(self.executar()[0], 0)
        self.assertEqual(self.executar()[0], 0)

    def test_trava_que_e_link_sai_com_1_sem_tocar_no_alvo(self):
        self.usar_dados("limpos")
        alvo = self.raiz / "alvo.txt"
        alvo.write_text("original")
        (self.dados / cli.ARQUIVO_TRAVA).symlink_to(alvo)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)
        self.assertEqual(alvo.read_text(), "original")
        self.assertFalse((self.dados / "output").exists())

    def test_trava_em_0600_e_data_em_0700(self):
        self.executar()
        trava = self.dados / cli.ARQUIVO_TRAVA
        self.assertEqual(stat.S_IMODE(trava.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.dados.stat().st_mode), 0o700)


class TestePastasConferidas(BaseExecutar):
    def test_data_aberta_sai_com_1_e_manda_fechar(self):
        self.usar_dados("limpos")
        self.dados.chmod(0o755)
        codigo, texto = self.executar()
        self.assertEqual(codigo, 1)
        self.assertIn("chmod 700 data", texto)
        for nome in ("output", "logs", cli.ARQUIVO_TRAVA):
            self.assertFalse((self.dados / nome).exists())
        self.assertEqual(stat.S_IMODE(self.dados.stat().st_mode), 0o755)

    def test_data_de_outro_usuario_sai_com_1(self):
        self.usar_dados("limpos")
        with mock.patch.object(
            cli_arquivos.os, "geteuid", return_value=os.geteuid() + 1
        ):
            codigo, texto = self.executar()
        self.assertEqual(codigo, 1)
        self.assertIn("outro usuário", texto)
        self.assertFalse((self.dados / "output").exists())

    def test_logs_com_escrita_para_outros_sai_com_1_sem_log(self):
        self.usar_dados("limpos")
        (self.dados / "logs").mkdir()
        (self.dados / "logs").chmod(0o777)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)
        self.assertEqual(list((self.dados / "logs").iterdir()), [])
        self.assertFalse((self.dados / "output").exists())

    def test_output_com_escrita_para_outros_sai_com_1_sem_saida(self):
        self.usar_dados("limpos")
        (self.dados / "output").mkdir()
        (self.dados / "output").chmod(0o777)
        codigo, _ = self.executar()
        self.assertEqual(codigo, 1)
        self.assertEqual(list((self.dados / "output").iterdir()), [])

    def test_gerar_com_data_aberta_sai_com_1_e_manda_fechar(self):
        self.dados.mkdir()
        self.dados.chmod(0o755)
        saida = io.StringIO()
        with (
            mock.patch.object(cli, "DADOS", self.dados),
            contextlib.redirect_stderr(saida),
            contextlib.redirect_stdout(saida),
        ):
            codigo = cli.main(["gerar"])
        self.assertEqual(codigo, 1)
        self.assertIn("chmod 700 data", saida.getvalue())
        self.assertEqual(list(self.dados.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

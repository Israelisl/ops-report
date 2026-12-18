import os
import smtplib
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ops_report import mailer
from ops_report.arquivos import ACIMA_DO_LIMITE
from ops_report.config import ConfigSMTP
from ops_report.mailer import (
    ESPERAS,
    TENTATIVAS,
    TIMEOUT,
    MensagemInvalida,
    enviar,
    enviar_relatorio,
    montar_mensagem,
)
from tests.apoio import limite_de_tempo

SENHA = "s3nh4-que-nao-pode-vazar"
PDF = b"%PDF-1.4 conteudo de teste\n%%EOF\n"
NOME_PDF = "relatorio-2026-12-17-20261217T060000Z-0a1b2c3d.pdf"
LOCAL = ConfigSMTP(
    host="localhost",
    porta=1025,
    remetente="ops@exemplo.test",
    destinatarios=("ana@exemplo.test", "bia@exemplo.test"),
    tls=False,
)
REMOTO = ConfigSMTP(
    host="smtp.exemplo.test",
    porta=587,
    remetente="ops@exemplo.test",
    destinatarios=("ana@exemplo.test",),
    tls=True,
    usuario="ops@exemplo.test",
    senha=SENHA,
)


def mensagem(config: ConfigSMTP = LOCAL, corpo: str = "Segue o relatório."):
    return montar_mensagem(config, "Relatório diário", corpo, PDF, NOME_PDF)


class BaseSmtp(unittest.TestCase):
    """Troca smtplib.SMTP do mailer por um mock: nenhum teste abre conexão."""

    def setUp(self):
        self.classe = self.enterContext(mock.patch("ops_report.mailer.smtplib.SMTP"))
        self.smtp = self.classe.return_value.__enter__.return_value
        self.smtp.send_message.return_value = {}
        self.esperas: list[float] = []

    def enviar(self, config=LOCAL, msg=None) -> bool:
        with limite_de_tempo(5):
            return enviar(config, msg or mensagem(config), esperar=self.esperas.append)

    def assertSemSegredo(self, saida: list[str]):
        for linha in saida:
            self.assertNotIn(SENHA, linha)


class TestMontarMensagem(unittest.TestCase):
    def test_sem_anexo_e_texto_puro(self):
        msg = montar_mensagem(LOCAL, "Alerta", "CPU: 95.0%")
        self.assertFalse(msg.is_multipart())
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertIn("CPU: 95.0%", msg.get_content())
        self.assertEqual(list(msg.iter_attachments()), [])

    def test_anexo_sem_nome_e_recusado(self):
        with self.assertRaises(MensagemInvalida):
            montar_mensagem(LOCAL, "Relatório", "corpo", PDF)

    def test_sem_anexo_ainda_recusa_assunto_com_quebra_de_linha(self):
        with self.assertRaises(MensagemInvalida):
            montar_mensagem(LOCAL, "Alerta\nBcc: x@exemplo.test", "corpo")

    def test_cabecalhos_corpo_e_anexo(self):
        msg = mensagem(corpo="Total: 200 entregas.")
        self.assertEqual(msg["From"], "ops@exemplo.test")
        self.assertEqual(msg["To"], "ana@exemplo.test, bia@exemplo.test")
        self.assertEqual(msg["Subject"], "Relatório diário")
        self.assertIsNone(msg["Cc"])
        self.assertIsNone(msg["Bcc"])
        self.assertTrue(msg.is_multipart())
        self.assertIn("Total: 200 entregas.", msg.get_body(("plain",)).get_content())
        anexos = list(msg.iter_attachments())
        self.assertEqual(len(anexos), 1)
        self.assertEqual(anexos[0].get_content_type(), "application/pdf")
        self.assertEqual(anexos[0].get_filename(), NOME_PDF)
        self.assertEqual(anexos[0].get_content(), PDF)

    def test_message_id_usa_o_dominio_do_remetente(self):
        self.assertTrue(mensagem()["Message-ID"].endswith("@exemplo.test>"))

    def test_assunto_com_quebra_de_linha_e_recusado(self):
        for assunto in (
            "Relatório\r\nBcc: x@y.test",
            "Relatório\nBcc: x@y.test",
            "Relatório\rBcc: x@y.test",
            "Relatório\u2028Bcc: x@y.test",
            "Relatório\x00",
        ):
            with self.subTest(assunto=assunto):
                with self.assertRaises(MensagemInvalida):
                    montar_mensagem(LOCAL, assunto, "corpo", PDF, NOME_PDF)

    def test_assunto_vazio_ou_longo_e_recusado(self):
        for assunto in ("", "x" * (mailer.MAX_ASSUNTO + 1)):
            with self.subTest(tamanho=len(assunto)):
                with self.assertRaises(MensagemInvalida):
                    montar_mensagem(LOCAL, assunto, "corpo", PDF, NOME_PDF)

    def test_nome_do_anexo_fora_do_formato_e_recusado(self):
        for nome in ("../x.pdf", "a.exe", "a\r\n.pdf", 'a".pdf', "x" * 200 + ".pdf"):
            with self.subTest(nome=nome):
                with self.assertRaises(MensagemInvalida):
                    montar_mensagem(LOCAL, "Assunto", "corpo", PDF, nome)

    def test_corpo_acima_do_limite_e_recusado(self):
        with self.assertRaises(MensagemInvalida):
            mensagem(corpo="x" * (mailer.MAX_CORPO + 1))


class TestEnviar(BaseSmtp):
    def test_local_conecta_com_timeout_sem_tls_e_sem_login(self):
        self.assertTrue(self.enviar())
        self.classe.assert_called_once_with(
            local_hostname="exemplo.test", timeout=TIMEOUT
        )
        self.smtp.connect.assert_called_once_with("localhost", 1025)
        self.assertEqual(TIMEOUT, 10)
        self.smtp.starttls.assert_not_called()
        self.smtp.login.assert_not_called()
        self.smtp.set_debuglevel.assert_not_called()

    def test_ehlo_usa_o_dominio_do_remetente_e_nunca_o_nome_da_maquina(self):
        with (
            mock.patch("socket.getfqdn", return_value="maquina-secreta.lan"),
            mock.patch("socket.gethostname", return_value="maquina-secreta"),
        ):
            for config in (LOCAL, REMOTO):
                with self.subTest(host=config.host):
                    self.classe.reset_mock()
                    self.assertTrue(self.enviar(config))
                    kwargs = self.classe.call_args.kwargs
                    self.assertEqual(kwargs["local_hostname"], "exemplo.test")
                    self.assertNotIn("maquina-secreta", repr(self.classe.call_args))

    def test_destinatarios_vem_so_da_configuracao(self):
        # Um motorista do CSV com endereço de e-mail só aparece no corpo.
        msg = mensagem(corpo="Rejeição: motorista 'x@atacante.test'")
        self.assertTrue(self.enviar(msg=msg))
        _, kwargs = self.smtp.send_message.call_args
        self.assertEqual(kwargs["to_addrs"], ["ana@exemplo.test", "bia@exemplo.test"])
        self.assertEqual(kwargs["from_addr"], "ops@exemplo.test")
        self.assertNotIn("atacante", msg["To"])

    def test_remoto_faz_starttls_verificado_antes_do_login(self):
        self.assertTrue(self.enviar(REMOTO))
        nomes = [c[0] for c in self.smtp.method_calls]
        self.assertLess(nomes.index("starttls"), nomes.index("login"))
        contexto = self.smtp.starttls.call_args.kwargs["context"]
        self.assertIsInstance(contexto, ssl.SSLContext)
        self.assertEqual(contexto.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(contexto.check_hostname)
        self.smtp.login.assert_called_once_with("ops@exemplo.test", SENHA)

    def test_servidor_sem_starttls_nao_recebe_a_senha(self):
        self.smtp.starttls.side_effect = smtplib.SMTPNotSupportedError("sem STARTTLS")
        with self.assertLogs("ops_report.mailer") as logs:
            self.assertFalse(self.enviar(REMOTO))
        self.smtp.login.assert_not_called()
        self.assertEqual(self.classe.call_count, 1)
        self.assertSemSegredo(logs.output)

    def test_certificado_invalido_nao_repete_nem_envia(self):
        self.smtp.starttls.side_effect = ssl.SSLCertVerificationError("certificado")
        with self.assertLogs("ops_report.mailer"):
            self.assertFalse(self.enviar(REMOTO))
        self.assertEqual(self.classe.call_count, 1)
        self.smtp.login.assert_not_called()
        self.smtp.send_message.assert_not_called()

    def test_credencial_sem_tls_e_recusada_sem_conectar(self):
        inseguro = ConfigSMTP(
            host="localhost",
            porta=1025,
            remetente="ops@exemplo.test",
            destinatarios=("ana@exemplo.test",),
            tls=False,
            usuario="ops@exemplo.test",
            senha=SENHA,
        )
        with self.assertLogs("ops_report.mailer") as logs:
            self.assertFalse(self.enviar(inseguro))
        self.classe.assert_not_called()
        self.assertSemSegredo(logs.output)

    def test_timeout_vira_aviso_e_o_fluxo_segue(self):
        self.classe.side_effect = TimeoutError("timed out")
        with self.assertLogs("ops_report.mailer", "WARNING") as logs:
            self.assertFalse(self.enviar())
        self.assertEqual(self.classe.call_count, TENTATIVAS)
        self.assertEqual(self.esperas, list(ESPERAS))
        self.assertTrue(any("TimeoutError" in linha for linha in logs.output))

    def test_tres_tentativas_com_espera_crescente(self):
        self.assertEqual(TENTATIVAS, 3)
        self.assertEqual(ESPERAS, (1, 2))

    def test_falha_duas_vezes_e_funciona_na_terceira(self):
        self.classe.side_effect = [
            ConnectionRefusedError("recusada"),
            smtplib.SMTPServerDisconnected("caiu"),
            self.classe.return_value,
        ]
        with self.assertLogs("ops_report.mailer", "WARNING"):
            self.assertTrue(self.enviar())
        self.assertEqual(self.classe.call_count, 3)
        self.assertEqual(self.esperas, [1, 2])
        self.smtp.send_message.assert_called_once()

    def test_resposta_4xx_e_transitoria(self):
        self.smtp.send_message.side_effect = [
            smtplib.SMTPDataError(421, b"tente depois"),
            {},
        ]
        with self.assertLogs("ops_report.mailer", "WARNING"):
            self.assertTrue(self.enviar())
        self.assertEqual(self.esperas, [1])

    def test_resposta_5xx_nao_repete(self):
        self.smtp.send_message.side_effect = smtplib.SMTPSenderRefused(
            550, b"recusado", "ops@exemplo.test"
        )
        with self.assertLogs("ops_report.mailer", "ERROR"):
            self.assertFalse(self.enviar())
        self.assertEqual(self.classe.call_count, 1)
        self.assertEqual(self.esperas, [])

    def test_destinatarios_todos_recusados_nao_repete(self):
        self.smtp.send_message.side_effect = smtplib.SMTPRecipientsRefused(
            {"ana@exemplo.test": (450, b"cheia")}
        )
        with self.assertLogs("ops_report.mailer", "ERROR"):
            self.assertFalse(self.enviar())
        self.assertEqual(self.classe.call_count, 1)

    def test_falha_de_autenticacao_nao_repete_e_nao_vaza_a_senha(self):
        # O servidor ecoar a credencial na resposta não pode levá-la ao log.
        self.smtp.login.side_effect = smtplib.SMTPAuthenticationError(
            535, f"credencial {SENHA} recusada".encode()
        )
        with self.assertLogs("ops_report.mailer", "DEBUG") as logs:
            self.assertFalse(self.enviar(REMOTO))
        self.assertEqual(self.classe.call_count, 1)
        self.assertEqual(self.esperas, [])
        self.smtp.send_message.assert_not_called()
        self.assertSemSegredo(logs.output)
        self.assertTrue(any("535" in linha for linha in logs.output))

    def test_envio_com_sucesso_nao_registra_a_senha(self):
        with self.assertLogs("ops_report.mailer", "DEBUG") as logs:
            self.assertTrue(self.enviar(REMOTO))
        self.assertSemSegredo(logs.output)

    def test_destinatario_parcialmente_recusado_vira_aviso(self):
        self.smtp.send_message.return_value = {"bia@exemplo.test": (550, b"x")}
        with self.assertLogs("ops_report.mailer", "WARNING") as logs:
            self.assertTrue(self.enviar())
        self.assertTrue(any("recusad" in linha for linha in logs.output))

    def test_erro_inesperado_de_rede_nao_derruba_o_fluxo(self):
        self.classe.side_effect = OSError("rede inalcançável")
        with self.assertLogs("ops_report.mailer", "ERROR"):
            self.assertFalse(self.enviar())


class TestCredencialForaDoAscii(BaseSmtp):
    def test_erro_de_codificacao_no_login_vira_falha_sem_o_caractere(self):
        senha = "senh\u00e1"
        self.smtp.login.side_effect = UnicodeEncodeError(
            "ascii", senha, 4, 5, "ordinal not in range(128)"
        )
        with self.assertLogs("ops_report.mailer", "ERROR") as logs:
            self.assertFalse(self.enviar(REMOTO))
        self.assertEqual(self.classe.call_count, 1)
        self.assertEqual(self.esperas, [])
        for linha in logs.output:
            self.assertNotIn("\u00e1", linha)
            self.assertNotIn("\\xe1", linha)
            self.assertIn("UnicodeEncodeError", linha)


def _continuacao_sem_fim(conexao: socket.socket, parar: threading.Event) -> None:
    while not parar.is_set():
        conexao.sendall(b"220-" + b"x" * 100 + b"\r\n")
        time.sleep(0.001)


def _gotejando(conexao: socket.socket, parar: threading.Event) -> None:
    conexao.sendall(b"220 ")
    while not parar.wait(0.05):
        conexao.sendall(b"x")


def _anuncia_starttls(conexao: socket.socket, parar: threading.Event) -> None:
    conexao.sendall(b"220 ok\r\n")
    with conexao.makefile("rb") as arquivo:
        for linha in arquivo:
            comando = linha.split()[0].upper()
            if comando == b"EHLO":
                conexao.sendall(b"250-exemplo\r\n250 STARTTLS\r\n")
            elif comando == b"STARTTLS":
                conexao.sendall(b"220 pronto\r\n")
                return
            else:
                conexao.sendall(b"502 nao\r\n")


class TestServidorHostil(unittest.TestCase):
    """Servidor SMTP real em 127.0.0.1 que nunca termina a resposta."""

    def servir(self, comportamento) -> ConfigSMTP:
        servidor = socket.create_server(("127.0.0.1", 0))
        # accept() bloqueado não acorda com close() de outra thread.
        servidor.settimeout(0.1)
        parar = threading.Event()

        def atender():
            while not parar.is_set():
                try:
                    conexao, _ = servidor.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                with conexao:
                    try:
                        comportamento(conexao, parar)
                    except OSError:
                        pass

        linha = threading.Thread(target=atender, daemon=True)
        linha.start()

        def encerrar():
            parar.set()
            servidor.close()
            linha.join(5)

        self.addCleanup(encerrar)
        porta = servidor.getsockname()[1]
        return ConfigSMTP(
            "127.0.0.1", porta, LOCAL.remetente, LOCAL.destinatarios, False
        )

    def enviar_ao_servidor(self, comportamento):
        config = self.servir(comportamento)
        esperas: list[float] = []
        with (
            mock.patch.object(mailer, "PRAZO_TOTAL", 0.5, create=True),
            self.assertLogs("ops_report.mailer", "WARNING") as logs,
            limite_de_tempo(5),
        ):
            inicio = time.monotonic()
            self.assertFalse(enviar(config, mensagem(config), esperar=esperas.append))
            duracao = time.monotonic() - inicio
        self.assertEqual(esperas, list(ESPERAS))
        self.assertLess(duracao, TENTATIVAS * 0.5 + 1)
        for linha in logs.output:
            self.assertNotIn("xxx", linha)
        return logs.output

    def test_linhas_de_continuacao_sem_fim_param_no_teto_de_bytes(self):
        self.assertEqual(mailer.MAX_BYTES_RESPOSTA, 64 * 1024)
        saida = self.enviar_ao_servidor(_continuacao_sem_fim)
        self.assertIn("SMTPServerDisconnected", saida[-1])

    def test_starttls_confere_o_certificado_pelo_nome_do_host(self):
        local = self.servir(_anuncia_starttls)
        config = ConfigSMTP(
            local.host, local.porta, local.remetente, local.destinatarios, True
        )
        contexto = mock.Mock()
        contexto.wrap_socket.side_effect = ssl.SSLError("certificado recusado")
        with (
            mock.patch("ops_report.mailer.ssl.create_default_context") as criar,
            self.assertLogs("ops_report.mailer", "ERROR"),
            limite_de_tempo(5),
        ):
            criar.return_value = contexto
            self.assertFalse(enviar(config, mensagem(config), esperar=lambda _: None))
        criar.assert_called_once_with()
        self.assertEqual(
            contexto.wrap_socket.call_args.kwargs["server_hostname"], "127.0.0.1"
        )

    def test_resposta_gotejando_para_no_prazo_total(self):
        saida = self.enviar_ao_servidor(_gotejando)
        self.assertIn("SMTPServerDisconnected", saida[-1])


class TestEnviarRelatorio(BaseSmtp):
    def setUp(self):
        super().setUp()
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pdf = self.pasta / NOME_PDF
        self.pdf.write_bytes(PDF)

    def relatorio(self, caminho=None, assunto="Relatório diário") -> bool:
        with limite_de_tempo(5):
            return enviar_relatorio(
                LOCAL,
                caminho or self.pdf,
                assunto,
                "corpo",
                esperar=self.esperas.append,
            )

    def test_envia_o_pdf_anexado(self):
        self.assertTrue(self.relatorio())
        msg = self.smtp.send_message.call_args.args[0]
        anexo = next(msg.iter_attachments())
        self.assertEqual(anexo.get_filename(), NOME_PDF)
        self.assertEqual(anexo.get_content(), PDF)

    def test_anexo_acima_do_limite_nao_e_enviado_e_vira_aviso(self):
        with mock.patch.object(mailer, "MAX_BYTES_ANEXO", len(PDF) - 1):
            with self.assertLogs("ops_report.mailer", "WARNING") as logs:
                self.assertFalse(self.relatorio())
        self.classe.assert_not_called()
        self.assertTrue(any(NOME_PDF in linha for linha in logs.output))
        texto = "\n".join(logs.output)
        self.assertIn(ACIMA_DO_LIMITE, texto)
        self.assertNotIn(str(len(PDF)), texto)

    def test_mensagem_invalida_vira_erro_com_o_motivo_constante(self):
        with self.assertLogs("ops_report.mailer", "ERROR") as logs:
            self.assertFalse(self.relatorio(assunto="a\nBcc: x@exemplo.test"))
        self.classe.assert_not_called()
        self.assertEqual(
            logs.output,
            ["ERROR:ops_report.mailer:e-mail não enviado: " + mailer.MOTIVO_ASSUNTO],
        )

    def test_mensagem_invalida_guarda_o_motivo(self):
        with self.assertRaises(MensagemInvalida) as contexto:
            mensagem(corpo="x" * (mailer.MAX_CORPO + 1))
        self.assertEqual(contexto.exception.motivo, mailer.MOTIVO_CORPO)
        self.assertEqual(str(contexto.exception), mailer.MOTIVO_CORPO)

    def test_limite_padrao_do_anexo(self):
        self.assertEqual(mailer.MAX_BYTES_ANEXO, 10 * 1024 * 1024)

    def test_anexo_ausente_vira_aviso(self):
        with self.assertLogs("ops_report.mailer", "WARNING"):
            self.assertFalse(self.relatorio(self.pasta / "nao-existe.pdf"))
        self.classe.assert_not_called()

    def test_anexo_fifo_nao_trava(self):
        fifo = self.pasta / "fifo.pdf"
        os.mkfifo(fifo, 0o600)
        with self.assertLogs("ops_report.mailer", "WARNING"):
            self.assertFalse(self.relatorio(fifo))
        self.classe.assert_not_called()

    def test_assunto_com_cabecalho_injetado_nao_e_enviado(self):
        with self.assertLogs("ops_report.mailer", "ERROR"):
            self.assertFalse(self.relatorio(assunto="Relatório\r\nBcc: x@y.test"))
        self.classe.assert_not_called()

    def test_timeout_nao_derruba_o_fluxo(self):
        self.classe.side_effect = TimeoutError("timed out")
        with self.assertLogs("ops_report.mailer", "WARNING"):
            self.assertFalse(self.relatorio())


class TestMainConfigInvalida(unittest.TestCase):
    def test_configuracao_invalida_sai_com_codigo_1(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdf = pasta / NOME_PDF
        pdf.write_bytes(PDF)
        for nome, conteudo, modo in (
            ("ausente", None, 0o600),
            ("permissao", "SMTP_HOST=localhost\n", 0o644),
            ("incompleta", "SMTP_HOST=localhost\n", 0o600),
        ):
            with self.subTest(caso=nome):
                env = pasta / nome
                if conteudo is not None:
                    env.write_text(conteudo)
                    os.chmod(env, modo)
                with (
                    mock.patch("ops_report.mailer.smtplib.SMTP") as classe,
                    mock.patch("sys.stderr"),
                ):
                    self.assertEqual(mailer.main([str(pdf), "--env", str(env)]), 1)
                classe.assert_not_called()


if __name__ == "__main__":
    unittest.main()

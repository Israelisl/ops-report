import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ops_report import health
from ops_report.arquivos import PERMISSAO_ABERTA
from ops_report.config import ConfigSMTP, LimitesHealth
from ops_report.health import (
    DISCO,
    INTERVALO_ALERTA,
    INTERVALO_CPU,
    MAX_BYTES_ESTADO,
    avaliar,
    medir,
    verificar,
)
from tests.apoio import limite_de_tempo, umask

LIMITES = LimitesHealth(cpu_max=80.0, memoria_max=90.0, disco_livre_min=20.0)
SMTP = ConfigSMTP(
    host="localhost",
    porta=1025,
    remetente="ops@exemplo.test",
    destinatarios=("ana@exemplo.test",),
    tls=False,
)
AGORA = 1_800_000_000.0
NORMAL = {"cpu": 30.0, "memoria": 50.0, "disco_usado": 40.0}


def identidade(pasta: Path) -> tuple[int, int]:
    info = pasta.stat()
    return info.st_dev, info.st_ino


def psutil_falso(cpu: float, memoria: float, disco_usado: float) -> mock.Mock:
    """psutil simulado; medidos guarda a identidade da pasta de cada disk_usage."""
    falso = mock.Mock()
    falso.cpu_percent.return_value = cpu
    falso.virtual_memory.return_value.percent = memoria
    falso.medidos = []
    uso = mock.Mock(percent=disco_usado)

    def disk_usage(descritor):
        info = os.fstat(descritor)
        falso.medidos.append((info.st_dev, info.st_ino))
        return uso

    falso.disk_usage.side_effect = disk_usage
    return falso


class TestAvaliar(unittest.TestCase):
    def test_tudo_dentro_do_limite_e_ok(self):
        saude = avaliar(30.0, 50.0, 60.0, LIMITES)
        self.assertEqual(saude.estado, "ok")
        self.assertEqual(saude.alertas, ())
        self.assertEqual((saude.cpu, saude.memoria, saude.disco_livre), (30, 50, 60))

    def test_cada_limite_dispara_sozinho(self):
        casos = {
            "cpu": (95.0, 50.0, 60.0),
            "memoria": (30.0, 95.0, 60.0),
            "disco": (30.0, 50.0, 5.0),
        }
        for nome, valores in casos.items():
            with self.subTest(nome=nome):
                saude = avaliar(*valores, LIMITES)
                self.assertEqual(saude.estado, "alerta")
                self.assertEqual(saude.alertas, (nome,))

    def test_valor_igual_ao_limite_nao_alerta(self):
        self.assertEqual(avaliar(80.0, 90.0, 20.0, LIMITES).estado, "ok")

    def test_varios_alertas_juntos_em_ordem_fixa(self):
        saude = avaliar(99.0, 99.0, 1.0, LIMITES)
        self.assertEqual(saude.alertas, ("cpu", "memoria", "disco"))


class TestMedir(unittest.TestCase):
    def test_le_psutil_com_intervalo_e_no_disco_fixo(self):
        falso = psutil_falso(cpu=12.5, memoria=40.0, disco_usado=70.0)
        with mock.patch("ops_report.health.psutil", falso):
            saude = medir(LIMITES)
        falso.cpu_percent.assert_called_once_with(interval=INTERVALO_CPU)
        esperado = DISCO if DISCO.is_dir() else health.RAIZ_PROJETO
        self.assertEqual(falso.medidos, [identidade(esperado)])
        self.assertGreater(INTERVALO_CPU, 0)
        self.assertTrue(DISCO.is_absolute())
        self.assertEqual((saude.cpu, saude.memoria), (12.5, 40.0))
        self.assertAlmostEqual(saude.disco_livre, 30.0)
        self.assertEqual(saude.estado, "ok")

    def test_disco_medido_e_a_pasta_data_do_projeto(self):
        raiz = Path(health.__file__).resolve().parent.parent
        self.assertEqual(health.RAIZ_PROJETO, raiz)
        self.assertEqual(DISCO, raiz / "data")
        existente = Path(self.enterContext(tempfile.TemporaryDirectory()))
        falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
        with (
            mock.patch.object(health, "DISCO", existente),
            mock.patch("ops_report.health.psutil", falso),
        ):
            medir(LIMITES)
        self.assertEqual(falso.medidos, [identidade(existente)])

    def test_data_que_e_link_ou_arquivo_vira_falha_sem_medir(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (raiz / "fora").mkdir()
        (raiz / "link").symlink_to(raiz / "fora")
        (raiz / "arquivo").write_bytes(b"x")
        for nome in ("link", "arquivo"):
            with self.subTest(nome=nome):
                falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
                with (
                    mock.patch.object(health, "DISCO", raiz / nome),
                    mock.patch("ops_report.health.psutil", falso),
                    self.assertLogs("ops_report.health", "WARNING"),
                ):
                    saude = medir(LIMITES)
                self.assertEqual(saude.estado, "falha")
                self.assertEqual(falso.medidos, [])

    def test_data_trocada_por_link_depois_de_aberta_mede_a_pasta_original(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data, fora = raiz / "data", raiz / "fora"
        data.mkdir()
        fora.mkdir()
        original = identidade(data)
        falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
        medir_real = falso.disk_usage.side_effect

        def trocar_e_medir(descritor):
            os.rename(data, raiz / "movida")
            os.symlink(fora, data)
            return medir_real(descritor)

        falso.disk_usage.side_effect = trocar_e_medir
        with (
            mock.patch.object(health, "DISCO", data),
            mock.patch("ops_report.health.psutil", falso),
        ):
            medir(LIMITES)
        self.assertEqual(falso.medidos, [original])

    def test_sem_a_pasta_data_mede_a_pasta_do_projeto(self):
        ausente = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
        with (
            mock.patch.object(health, "DISCO", ausente),
            mock.patch("ops_report.health.psutil", falso),
        ):
            medir(LIMITES)
        self.assertEqual(falso.medidos, [identidade(health.RAIZ_PROJETO)])

    def test_disco_nao_muda_com_variaveis_do_env(self):
        esperado = DISCO if DISCO.is_dir() else health.RAIZ_PROJETO
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = pasta / ".env"
        extras = {"DISCO": "/", "HEALTH_DISCO": "/etc", "PASTA_DADOS": str(pasta)}
        env.write_text(
            "SMTP_HOST=localhost\nSMTP_PORTA=1025\n"
            "SMTP_REMETENTE=ops@exemplo.test\nSMTP_DESTINATARIOS=ana@exemplo.test\n"
            + "".join(f"{nome}={valor}\n" for nome, valor in extras.items())
        )
        os.chmod(env, 0o600)
        falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
        with (
            mock.patch.dict(os.environ, extras),
            mock.patch("ops_report.health.psutil", falso),
            mock.patch("ops_report.health.enviar", return_value=True),
            mock.patch.object(health, "CAMINHO_ESTADO", pasta / "estado.json"),
            limite_de_tempo(5),
        ):
            self.assertEqual(health.main(["--env", str(env)]), 0)
        self.assertEqual(falso.medidos, [identidade(esperado)])

    def test_disco_nao_vem_de_parametro(self):
        with self.assertRaises(TypeError):
            medir(LIMITES, "/tmp")


class BaseVerificar(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.estado = self.pasta / "estado" / "health.json"
        self.enviar = self.enterContext(
            mock.patch("ops_report.health.enviar", return_value=True)
        )
        self.agora = AGORA

    def rodar(self, cpu=30.0, memoria=50.0, disco_usado=40.0):
        falso = psutil_falso(cpu, memoria, disco_usado)
        with mock.patch("ops_report.health.psutil", falso), limite_de_tempo(5):
            return verificar(LIMITES, SMTP, self.estado, agora=lambda: self.agora)

    def corpo_enviado(self, indice: int = -1) -> str:
        mensagem = self.enviar.call_args_list[indice].args[1]
        return mensagem.get_content()


class TestAlertaNaoEnviado(BaseVerificar):
    def test_envio_do_alerta_que_falha_fica_marcado(self):
        self.enviar.return_value = False
        saude = self.rodar(cpu=95.0)
        self.assertTrue(saude.alerta_nao_enviado)
        self.assertFalse(self.estado.exists())

    def test_alerta_enviado_nao_fica_marcado(self):
        self.assertFalse(self.rodar(cpu=95.0).alerta_nao_enviado)

    def test_sem_alerta_nao_fica_marcado(self):
        self.assertFalse(self.rodar().alerta_nao_enviado)
        self.enviar.assert_not_called()

    def test_alerta_repetido_no_intervalo_nao_e_falha(self):
        self.rodar(cpu=95.0)
        self.agora += 60
        self.enviar.return_value = False
        saude = self.rodar(cpu=96.0)
        self.assertFalse(saude.alerta_nao_enviado)
        self.assertEqual(self.enviar.call_count, 1)


class TestVerificar(BaseVerificar):
    def test_normal_nao_envia_nem_grava_estado(self):
        saude = self.rodar()
        self.assertEqual(saude.estado, "ok")
        self.enviar.assert_not_called()
        self.assertFalse(self.estado.exists())

    def test_cada_alerta_envia_um_email_com_o_valor_e_o_limite(self):
        casos = {
            "CPU": {"cpu": 95.0},
            "Memória": {"memoria": 97.0},
            "Disco livre": {"disco_usado": 95.0},
        }
        for rotulo, valores in casos.items():
            with self.subTest(rotulo=rotulo):
                self.enviar.reset_mock()
                self.estado.unlink(missing_ok=True)
                saude = self.rodar(**{**NORMAL, **valores})
                self.assertEqual(saude.estado, "alerta")
                self.enviar.assert_called_once()
                self.assertIs(self.enviar.call_args.args[0], SMTP)
                corpo = self.corpo_enviado()
                self.assertIn(f"{rotulo}:", corpo)
                self.assertIn("ALERTA", corpo)

    def test_alerta_sai_no_assunto(self):
        self.rodar(cpu=95.0)
        mensagem = self.enviar.call_args.args[1]
        self.assertIn("cpu", mensagem["Subject"])

    def test_dois_alertas_iguais_seguidos_enviam_um_so_email(self):
        self.rodar(cpu=95.0)
        self.agora += 60
        self.rodar(cpu=96.0)
        self.assertEqual(self.enviar.call_count, 1)

    def test_alerta_igual_depois_do_intervalo_envia_de_novo(self):
        self.rodar(cpu=95.0)
        self.agora += INTERVALO_ALERTA
        self.rodar(cpu=95.0)
        self.assertEqual(self.enviar.call_count, 2)

    def test_alerta_diferente_envia_mesmo_dentro_do_intervalo(self):
        self.rodar(cpu=95.0)
        self.agora += 60
        self.rodar(cpu=95.0, disco_usado=95.0)
        self.assertEqual(self.enviar.call_count, 2)

    def test_pasta_do_estado_e_data_criada_em_0700_mesmo_com_umask_zero(self):
        self.assertEqual(health.CAMINHO_ESTADO.parent, health.RAIZ_PROJETO / "data")
        with umask(0):
            self.rodar(cpu=95.0)
        self.assertEqual(os.stat(self.estado.parent).st_mode & 0o777, 0o700)

    def test_estado_gravado_em_0600(self):
        self.rodar(cpu=95.0)
        self.assertEqual(os.stat(self.estado).st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads(self.estado.read_text()),
            {"alertas": ["cpu"], "enviado_em": AGORA},
        )

    def test_falha_no_envio_nao_grava_estado_e_tenta_de_novo(self):
        self.enviar.return_value = False
        self.rodar(cpu=95.0)
        self.assertFalse(self.estado.exists())
        self.agora += 60
        self.rodar(cpu=95.0)
        self.assertEqual(self.enviar.call_count, 2)

    def test_falha_ao_gravar_estado_vira_aviso(self):
        self.estado.parent.mkdir(mode=0o700)
        self.estado.with_name(self.estado.name + ".0badcafe.tmp").write_text("")
        with (
            mock.patch(
                "ops_report.arquivos.secrets.token_hex", return_value="0badcafe"
            ),
            self.assertLogs("ops_report.health", "WARNING") as logs,
        ):
            saude = self.rodar(cpu=95.0)
        self.assertEqual(saude.estado, "alerta")
        self.assertIn("FileExistsError", "\n".join(logs.output))

    def test_pasta_do_estado_que_e_link_vira_aviso_sem_gravar_no_alvo(self):
        fora = self.pasta / "fora"
        fora.mkdir()
        self.estado.parent.symlink_to(fora)
        with self.assertLogs("ops_report.health", "WARNING") as logs:
            saude = self.rodar(cpu=95.0)
        self.assertEqual(saude.estado, "alerta")
        self.assertIn("ArquivoRecusado", "\n".join(logs.output))
        self.assertEqual(list(fora.iterdir()), [])

    def test_pasta_do_estado_aberta_vira_aviso_sem_gravar(self):
        self.estado.parent.mkdir(mode=0o700)
        self.estado.parent.chmod(0o755)
        with self.assertLogs("ops_report.health", "WARNING") as logs:
            saude = self.rodar(cpu=95.0)
        self.assertEqual(saude.estado, "alerta")
        self.assertIn("ArquivoRecusado", "\n".join(logs.output))
        self.assertEqual(list(self.estado.parent.iterdir()), [])


class TestEstadoHostil(BaseVerificar):
    """Estado ilegível nunca derruba nem silencia o alerta: o e-mail sai."""

    def gravar_estado(self, conteudo: bytes, modo: int = 0o600) -> None:
        self.estado.parent.mkdir(exist_ok=True)
        self.estado.write_bytes(conteudo)
        os.chmod(self.estado, modo)

    def assertEnviaComAviso(self):
        with self.assertLogs("ops_report.health", "WARNING"):
            self.rodar(cpu=95.0)
        self.enviar.assert_called_once()

    def test_conteudos_invalidos(self):
        recente = AGORA - 60
        casos = {
            "nao_json": b"{nao e json",
            "lista": b"[]",
            "sem_campos": b"{}",
            "alertas_nao_lista": json.dumps(
                {"alertas": "cpu", "enviado_em": recente}
            ).encode(),
            "alerta_desconhecido": json.dumps(
                {"alertas": ["x"], "enviado_em": recente}
            ).encode(),
            "horario_texto": json.dumps(
                {"alertas": ["cpu"], "enviado_em": "ontem"}
            ).encode(),
            "horario_booleano": b'{"alertas": ["cpu"], "enviado_em": true}',
            "horario_nan": b'{"alertas": ["cpu"], "enviado_em": NaN}',
            "horario_inteiro_enorme": b'{"alertas": ["cpu"], "enviado_em": -'
            + b"9" * 400
            + b"}",
            "horario_futuro": json.dumps(
                {"alertas": ["cpu"], "enviado_em": AGORA + 10}
            ).encode(),
            "utf8_invalido": b"\xff\xfe",
            "grande": b" " * (MAX_BYTES_ESTADO + 1),
        }
        for nome, conteudo in casos.items():
            with self.subTest(nome=nome):
                self.enviar.reset_mock()
                self.gravar_estado(conteudo)
                self.assertEnviaComAviso()

    def test_estado_com_permissao_aberta_e_ignorado(self):
        conteudo = json.dumps({"alertas": ["cpu"], "enviado_em": AGORA - 60})
        self.gravar_estado(conteudo.encode(), 0o666)
        self.assertEnviaComAviso()

    def test_aviso_de_estado_recusado_leva_so_o_motivo_constante(self):
        conteudo = json.dumps({"alertas": ["cpu"], "enviado_em": AGORA - 60})
        self.gravar_estado(conteudo.encode(), 0o666)
        with self.assertLogs("ops_report.health", "WARNING") as logs:
            self.rodar(cpu=95.0)
        texto = "\n".join(logs.output)
        self.assertIn(PERMISSAO_ABERTA, texto)
        self.assertNotIn("0666", texto)

    def test_estado_que_e_diretorio_e_ignorado(self):
        self.estado.parent.mkdir(mode=0o700)
        self.estado.mkdir()
        with self.assertLogs("ops_report.health", "WARNING"):
            self.rodar(cpu=95.0)
        self.enviar.assert_called_once()

    def test_estado_que_e_fifo_nao_trava(self):
        self.estado.parent.mkdir(mode=0o700)
        os.mkfifo(self.estado, 0o600)
        self.assertEnviaComAviso()

    def test_aviso_nao_repete_o_conteudo_do_arquivo(self):
        self.gravar_estado(b"SEGREDO-NO-ESTADO")
        with self.assertLogs("ops_report.health", "WARNING") as logs:
            self.rodar(cpu=95.0)
        self.assertNotIn("SEGREDO-NO-ESTADO", "\n".join(logs.output))


class TestModulo(unittest.TestCase):
    def test_estado_padrao_fica_fora_do_repositorio_versionado(self):
        raiz = Path(health.__file__).resolve().parent.parent
        self.assertTrue(health.CAMINHO_ESTADO.is_relative_to(raiz / "data"))


class TestFalhaDoPsutil(unittest.TestCase):
    """Exceção do psutil vira falha técnica com texto fixo e código de saída 1."""

    DETALHE = "detalhe-secreto /home/usuario/maquina-x"

    def psutil_quebrado(self, metodo: str) -> mock.Mock:
        falso = psutil_falso(cpu=1.0, memoria=1.0, disco_usado=1.0)
        getattr(falso, metodo).side_effect = PermissionError(self.DETALHE)
        return falso

    def test_medir_devolve_falha_tecnica_sem_o_texto_da_excecao(self):
        for metodo in ("cpu_percent", "virtual_memory", "disk_usage"):
            with self.subTest(metodo=metodo):
                falso = self.psutil_quebrado(metodo)
                with (
                    mock.patch("ops_report.health.psutil", falso),
                    self.assertLogs("ops_report.health", "WARNING") as logs,
                ):
                    saude = medir(LIMITES)
                self.assertEqual(saude.estado, "falha")
                self.assertEqual(saude.falha, health.MOTIVO_FALHA_MEDICAO)
                self.assertEqual(saude.alertas, ())
                saida = "\n".join(logs.output)
                self.assertIn("PermissionError", saida)
                self.assertNotIn("detalhe-secreto", saida)
                self.assertNotIn("maquina-x", saida)

    def test_verificar_nao_propaga_nem_envia_alerta(self):
        with (
            mock.patch("ops_report.health.psutil", self.psutil_quebrado("cpu_percent")),
            mock.patch("ops_report.health.enviar") as enviar,
            self.assertLogs("ops_report.health", "WARNING"),
        ):
            saude = verificar(LIMITES, SMTP, Path("/nao/usado.json"))
        self.assertEqual(saude.estado, "falha")
        enviar.assert_not_called()

    def test_main_sai_com_codigo_1(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = pasta / ".env"
        env.write_text(
            "SMTP_HOST=localhost\nSMTP_PORTA=1025\n"
            "SMTP_REMETENTE=ops@exemplo.test\nSMTP_DESTINATARIOS=ana@exemplo.test\n"
        )
        os.chmod(env, 0o600)
        with (
            mock.patch("ops_report.health.psutil", self.psutil_quebrado("disk_usage")),
            mock.patch("ops_report.health.enviar") as enviar,
            self.assertLogs("ops_report.health", "WARNING") as logs,
        ):
            self.assertEqual(health.main(["--env", str(env)]), 1)
        enviar.assert_not_called()
        self.assertNotIn("detalhe-secreto", "\n".join(logs.output))


class TestMainConfigInvalida(unittest.TestCase):
    def test_configuracao_invalida_sai_com_codigo_1(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for nome, conteudo, modo in (
            ("ausente", None, 0o600),
            ("permissao", "SMTP_HOST=localhost\n", 0o644),
            ("incompleta", "SMTP_HOST=localhost\n", 0o600),
            ("limite", "HEALTH_CPU_MAX=200\n", 0o600),
        ):
            with self.subTest(caso=nome):
                env = pasta / nome
                if conteudo is not None:
                    env.write_text(conteudo)
                    os.chmod(env, modo)
                with (
                    mock.patch("ops_report.health.psutil") as falso,
                    mock.patch("sys.stderr"),
                ):
                    self.assertEqual(health.main(["--env", str(env)]), 1)
                falso.cpu_percent.assert_not_called()


if __name__ == "__main__":
    unittest.main()

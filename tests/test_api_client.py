import io
import json
import os
import secrets
import socket
import threading
import time
import unittest
from datetime import UTC, datetime
from unittest import mock

import requests
from urllib3.connection import HTTPSConnection

from ops_report import api_client, dono
from ops_report.api_client import (
    ESPERAS,
    MAX_BYTES_CORPO,
    MAX_REJEICOES,
    TENTATIVAS,
    TIMEOUT,
    enviar_relatorio,
    montar_relatorio,
)
from ops_report.config import ConfigClienteAPI
from ops_report.models import Contagens, Rejeicao, ResumoExecucao
from ops_report.web import app as web_app
from ops_report.web.relatorio import MAX_REJEICOES as MAX_REJEICOES_API
from ops_report.web.relatorio import validar_relatorio

TOKEN = secrets.token_urlsafe(32)
CONFIG = ConfigClienteAPI(url="http://127.0.0.1:5000", token=TOKEN)
INICIO = datetime(2026, 12, 18, 6, 0, 0, tzinfo=UTC)
FIM = datetime(2026, 12, 18, 6, 0, 9, tzinfo=UTC)


def resumo(rejeitadas: int = 0) -> ResumoExecucao:
    return ResumoExecucao(
        run_id="20261218T060000Z-0a1b2c3d",
        inicio=INICIO,
        fim=FIM,
        contagens=Contagens(
            entregas=10, validas=10 - rejeitadas, rejeitadas=rejeitadas
        ),
        status="concluido_com_rejeicoes" if rejeitadas else "concluido",
    )


def rejeicoes(quantidade: int) -> list[Rejeicao]:
    return [
        Rejeicao(i + 2, "placa", f"valor {i}", "placa inválida")
        for i in range(quantidade)
    ]


class AdaptadorFalso:
    """Troca HTTPAdapter.send: guarda cada pedido e devolve as respostas da fila.

    Um item da fila que é exceção é levantado, como faria a rede.
    """

    def __init__(self, *respostas):
        self.fila = list(respostas)
        self.pedidos = []
        self.argumentos = []

    def __call__(self, adaptador, pedido, **kwargs):
        self.pedidos.append(pedido)
        self.argumentos.append(kwargs)
        item = self.fila.pop(0)
        if isinstance(item, BaseException):
            raise item
        resposta = requests.Response()
        resposta.status_code = item
        resposta.raw = io.BytesIO(b"texto do servidor que nunca vai para o log")
        resposta.url = pedido.url
        resposta.request = pedido
        if 300 <= item < 400:
            resposta.headers["Location"] = "http://atacante.exemplo.test/roubar"
        return resposta


class BaseCliente(unittest.TestCase):
    def enviar(self, *respostas, relatorio=None):
        falso = AdaptadorFalso(*respostas)
        esperas = []
        with mock.patch.object(
            requests.adapters.HTTPAdapter, "send", autospec=True, side_effect=falso
        ):
            ok = enviar_relatorio(
                CONFIG,
                relatorio or montar_relatorio(resumo(), []),
                esperar=esperas.append,
            )
        return ok, falso, esperas


class TestMontarRelatorio(unittest.TestCase):
    def test_tetos_iguais_aos_da_api(self):
        self.assertEqual(MAX_REJEICOES, MAX_REJEICOES_API)
        self.assertEqual(MAX_BYTES_CORPO, web_app.MAX_CORPO)

    def test_payload_passa_na_validacao_da_api(self):
        relatorio = montar_relatorio(resumo(3), rejeicoes(3))
        self.assertEqual(
            validar_relatorio(relatorio)["rejeicoes"], relatorio["rejeicoes"]
        )

    def test_manda_no_maximo_1000_rejeicoes_com_as_contagens_reais(self):
        relatorio = montar_relatorio(resumo(5), rejeicoes(MAX_REJEICOES + 500))
        self.assertEqual(len(relatorio["rejeicoes"]), MAX_REJEICOES)
        self.assertEqual(relatorio["rejeicoes"][0]["linha"], 2)
        self.assertEqual(relatorio["contagens"]["rejeitadas"], 5)
        validar_relatorio(relatorio)

    def test_corpo_cabe_no_limite_da_api_mesmo_com_valores_longos(self):
        """1000 valores de 200 caracteres de 4 bytes passariam de 1 MiB."""
        longas = [
            Rejeicao(i + 2, "motorista", "\U0001f600" * 200, "nome inválido")
            for i in range(MAX_REJEICOES)
        ]
        relatorio = montar_relatorio(resumo(5), longas)
        corpo = api_client.codificar(relatorio)
        self.assertLessEqual(len(corpo), MAX_BYTES_CORPO)
        self.assertGreater(len(relatorio["rejeicoes"]), 0)
        validar_relatorio(json.loads(corpo))


class TestEnviarRelatorio(BaseCliente):
    def test_sucesso_manda_token_json_timeout_e_sem_redirecionamento(self):
        ok, falso, esperas = self.enviar(201)
        self.assertTrue(ok)
        self.assertEqual(esperas, [])
        pedido, argumentos = falso.pedidos[0], falso.argumentos[0]
        self.assertEqual(pedido.method, "POST")
        self.assertEqual(pedido.url, "http://127.0.0.1:5000/v1/reports")
        self.assertEqual(pedido.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(pedido.headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(pedido.body)["run_id"], resumo().run_id)
        self.assertEqual(argumentos["timeout"], TIMEOUT)
        self.assertEqual(TIMEOUT, (3, 10))
        self.assertIs(argumentos["verify"], True)

    def test_302_nao_e_seguido(self):
        with self.assertLogs("ops_report.api_client", "WARNING") as logs:
            ok, falso, _ = self.enviar(302)
        self.assertFalse(ok)
        self.assertEqual(len(falso.pedidos), 1)
        self.assertNotIn("atacante", "\n".join(logs.output))

    def test_503_e_depois_201_funciona_com_espera(self):
        ok, falso, esperas = self.enviar(503, 201)
        self.assertTrue(ok)
        self.assertEqual(len(falso.pedidos), 2)
        self.assertEqual(esperas, [ESPERAS[0]])

    def test_timeout_repete_ate_3_vezes(self):
        erro = requests.exceptions.ReadTimeout("lento")
        with self.assertLogs("ops_report.api_client", "WARNING"):
            ok, falso, esperas = self.enviar(erro, erro, erro)
        self.assertFalse(ok)
        self.assertEqual(len(falso.pedidos), TENTATIVAS)
        self.assertEqual(TENTATIVAS, 3)
        self.assertEqual(esperas, list(ESPERAS))

    def test_timeout_e_depois_sucesso(self):
        ok, falso, _ = self.enviar(requests.exceptions.ConnectTimeout("lento"), 201)
        self.assertTrue(ok)
        self.assertEqual(len(falso.pedidos), 2)

    def test_5xx_esgotado_vira_falha(self):
        with self.assertLogs("ops_report.api_client", "WARNING"):
            ok, falso, _ = self.enviar(500, 502, 503)
        self.assertFalse(ok)
        self.assertEqual(len(falso.pedidos), 3)

    def test_400_401_413_e_429_nao_repetem(self):
        for codigo in (400, 401, 413, 429):
            with self.subTest(codigo=codigo):
                with self.assertLogs("ops_report.api_client", "WARNING") as logs:
                    ok, falso, esperas = self.enviar(codigo)
                self.assertFalse(ok)
                self.assertEqual(len(falso.pedidos), 1)
                self.assertEqual(esperas, [])
                self.assertIn(str(codigo), "\n".join(logs.output))

    def test_409_conta_como_registrado(self):
        """Repetição de um envio que chegou mas cuja resposta se perdeu."""
        ok, _, _ = self.enviar(409)
        self.assertTrue(ok)

    def test_api_fora_do_ar_vira_falha_sem_repetir(self):
        with self.assertLogs("ops_report.api_client", "WARNING") as logs:
            ok, falso, _ = self.enviar(requests.exceptions.ConnectionError("recusada"))
        self.assertFalse(ok)
        self.assertEqual(len(falso.pedidos), 1)
        self.assertIn("ConnectionError", "\n".join(logs.output))

    def test_log_sem_token_url_nem_texto_do_servidor(self):
        erro = requests.exceptions.ConnectionError(f"falhou em {CONFIG.url} {TOKEN}")
        with self.assertLogs("ops_report.api_client", "DEBUG") as logs:
            self.enviar(erro)
            self.enviar(401)
            self.enviar(201)
        texto = "\n".join(logs.output)
        self.assertNotIn(TOKEN, texto)
        self.assertNotIn("127.0.0.1", texto)
        self.assertNotIn("texto do servidor", texto)

    def test_proxy_e_netrc_do_ambiente_nao_recebem_o_token(self):
        ambiente = {
            "HTTP_PROXY": "http://proxy.exemplo.test:3128",
            "HTTPS_PROXY": "http://proxy.exemplo.test:3128",
            "ALL_PROXY": "http://proxy.exemplo.test:3128",
            "NO_PROXY": "",
        }
        with (
            mock.patch.dict(os.environ, ambiente),
            mock.patch("requests.sessions.get_netrc_auth", return_value=("u", "p")),
        ):
            ok, falso, _ = self.enviar(201)
        self.assertTrue(ok)
        self.assertFalse(any(falso.argumentos[0]["proxies"].values()))
        self.assertEqual(falso.pedidos[0].headers["Authorization"], f"Bearer {TOKEN}")

    def test_erro_inesperado_do_requests_vira_falha(self):
        with self.assertLogs("ops_report.api_client", "WARNING"):
            ok, _, _ = self.enviar(requests.exceptions.SSLError("certificado"))
        self.assertFalse(ok)

    def test_prazo_total_interrompe_as_tentativas(self):
        relogio = iter([0.0, 100.0, 200.0, 300.0])
        with mock.patch.object(api_client.time, "monotonic", lambda: next(relogio)):
            with self.assertLogs("ops_report.api_client", "WARNING"):
                ok, falso, _ = self.enviar(503, 503, 503)
        self.assertFalse(ok)
        self.assertEqual(len(falso.pedidos), 1)


class ServidorLocal:
    """Servidor TCP de verdade em 127.0.0.1; `atender` recebe cada conexão."""

    def __init__(self, caso: unittest.TestCase, atender, antes_de_aceitar=None):
        self.recebido = b""
        self.clientes = []
        self.atendidas = threading.Semaphore(0)
        self._atender = atender
        self._antes = antes_de_aceitar
        self._ouvinte = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._ouvinte.getsockname()[1]}"
        linha = threading.Thread(target=self._rodar, daemon=True)
        linha.start()
        caso.addCleanup(linha.join, 5)
        caso.addCleanup(self._ouvinte.close)
        caso.addCleanup(self._ouvinte.shutdown, socket.SHUT_RDWR)

    def _rodar(self):
        if self._antes:
            self._antes()
        while True:
            try:
                conexao, cliente = self._ouvinte.accept()
            except OSError:
                return
            self.clientes.append(cliente)
            with conexao:
                conexao.settimeout(5)
                try:
                    self._atender(self, conexao)
                except OSError:
                    pass
            self.atendidas.release()

    def recebido_ate_o_fim(self, conexoes: int = 1) -> bytes:
        """O que chegou depois de o servidor terminar com as conexões."""
        for _ in range(conexoes):
            if not self.atendidas.acquire(timeout=5):
                raise AssertionError("o servidor não terminou a conexão")
        return self.recebido

    def ler_pedido(self, conexao):
        while b'"rejeicoes": []}' not in self.recebido:
            pedaco = conexao.recv(65536)
            if not pedaco:
                return
            self.recebido += pedaco


def responder_201(servidor, conexao):
    servidor.ler_pedido(conexao)
    conexao.sendall(b"HTTP/1.1 201 CREATED\r\nContent-Length: 0\r\n\r\n")


class BaseServidorLocal(unittest.TestCase):
    def enviar(self, url):
        inicio = time.monotonic()
        ok = enviar_relatorio(
            ConfigClienteAPI(url=url, token=TOKEN),
            montar_relatorio(resumo(), []),
            esperar=lambda _: None,
        )
        return ok, time.monotonic() - inicio


class TestDonoDoServidor(BaseServidorLocal):
    def test_servidor_do_proprio_usuario_recebe_o_token(self):
        servidor = ServidorLocal(self, responder_201)
        ok, _ = self.enviar(servidor.url)
        self.assertTrue(ok)
        self.assertIn(f"Bearer {TOKEN}".encode(), servidor.recebido)

    def test_servidor_de_outro_usuario_nao_recebe_nenhum_byte(self):
        for uid in (os.getuid() + 1, 0 if os.getuid() else 1):
            with self.subTest(uid=uid):
                servidor = ServidorLocal(self, ServidorLocal.ler_pedido)
                with (
                    mock.patch.object(dono, "uid_do_servidor", return_value=uid),
                    self.assertLogs("ops_report.api_client", "WARNING") as logs,
                ):
                    ok, _ = self.enviar(servidor.url)
                self.assertFalse(ok)
                self.assertEqual(servidor.recebido_ate_o_fim(), b"")
                self.assertEqual(len(servidor.clientes), 1)
                self.assertIn("relatório não registrado", logs.output[0])
                self.assertNotIn(TOKEN, logs.output[0])

    def test_dono_ilegivel_nao_envia(self):
        servidor = ServidorLocal(self, ServidorLocal.ler_pedido)
        with (
            mock.patch.object(dono, "uid_do_servidor", return_value=None),
            mock.patch.object(api_client, "ESPERA_DONO", 0.2),
            self.assertLogs("ops_report.api_client", "WARNING"),
        ):
            ok, duracao = self.enviar(servidor.url)
        self.assertFalse(ok)
        self.assertEqual(servidor.recebido_ate_o_fim(), b"")
        self.assertLess(duracao, 2)

    def test_confere_a_propria_conexao_do_envio(self):
        conferidos = []

        def conferir(conexao):
            conferidos.append(conexao.getsockname())
            return os.getuid()

        servidor = ServidorLocal(self, responder_201)
        with mock.patch.object(dono, "uid_do_servidor", side_effect=conferir):
            ok, _ = self.enviar(servidor.url)
        self.assertTrue(ok)
        self.assertEqual(conferidos, servidor.clientes)

    def test_espera_o_servidor_aceitar_a_conexao(self):
        servidor = ServidorLocal(
            self, responder_201, antes_de_aceitar=lambda: time.sleep(0.3)
        )
        ok, _ = self.enviar(servidor.url)
        self.assertTrue(ok)

    def test_toda_tentativa_e_conferida(self):
        """O impostor pode tomar a porta entre uma tentativa e outra."""

        def responder_503(servidor, conexao):
            servidor.ler_pedido(conexao)
            conexao.sendall(b"HTTP/1.1 503 X\r\nContent-Length: 0\r\n\r\n")

        servidor = ServidorLocal(self, responder_503)
        donos = [os.getuid(), os.getuid() + 1]
        with (
            mock.patch.object(dono, "uid_do_servidor", side_effect=donos),
            self.assertLogs("ops_report.api_client", "WARNING"),
        ):
            ok, _ = self.enviar(servidor.url)
        self.assertFalse(ok)
        self.assertEqual(servidor.recebido_ate_o_fim(2).count(TOKEN.encode()), 1)
        self.assertEqual(len(servidor.clientes), 2)

    def test_https_no_loopback_confere_e_fora_dele_nao(self):
        for host, conferencias in (
            ("127.0.0.1", 1),
            ("localhost", 1),
            ("::1", 1),
            ("api.exemplo.test", 0),
        ):
            with (
                self.subTest(host=host),
                mock.patch.object(HTTPSConnection, "connect") as conectar,
                mock.patch.object(
                    dono, "uid_do_servidor", return_value=os.getuid()
                ) as conferir,
            ):
                api_client._ConexaoHTTPS(
                    host, port=443, timeout=3, prazo=time.monotonic() + 5
                ).connect()
                conectar.assert_called_once_with()
                self.assertEqual(conferir.call_count, conferencias)


def gotejar(servidor, conexao):
    """Um byte de cabeçalho por vez, sem nunca terminar a resposta."""
    servidor.ler_pedido(conexao)
    conexao.sendall(b"HTTP/1.1 201 CREATED\r\nX-Lento: ")
    for _ in range(80):
        time.sleep(0.05)
        conexao.sendall(b"a")


def inundar(inicio: bytes, bloco: bytes):
    """Repete o bloco até o cliente fechar ou até 8 MiB."""

    def atender(servidor, conexao):
        servidor.ler_pedido(conexao)
        conexao.sendall(inicio)
        servidor.enviados = 0
        while servidor.enviados < 8 * 1024 * 1024:
            conexao.sendall(bloco)
            servidor.enviados += len(bloco)

    return atender


class TestLimitesDaConversa(BaseServidorLocal):
    def test_servidor_que_goteja_nao_passa_do_prazo_total(self):
        """Cada byte chega antes dos 10 s por leitura: só o prazo total corta."""
        servidor = ServidorLocal(self, gotejar)
        with (
            mock.patch.object(api_client, "PRAZO_TOTAL", 0.5),
            self.assertLogs("ops_report.api_client", "WARNING") as logs,
        ):
            ok, duracao = self.enviar(servidor.url)
        self.assertFalse(ok)
        self.assertLess(duracao, 2)
        self.assertIn("1 tentativa(s)", logs.output[0])

    def test_o_prazo_vale_para_todas_as_tentativas_juntas(self):
        def responder_503(servidor, conexao):
            servidor.recebido = b""
            servidor.ler_pedido(conexao)
            time.sleep(0.5)
            conexao.sendall(b"HTTP/1.1 503 X\r\nContent-Length: 0\r\n\r\n")

        servidor = ServidorLocal(self, responder_503)
        with (
            mock.patch.object(api_client, "PRAZO_TOTAL", 0.7),
            self.assertLogs("ops_report.api_client", "WARNING"),
        ):
            ok, duracao = self.enviar(servidor.url)
        self.assertFalse(ok)
        self.assertLess(duracao, 0.95)

    def test_servidor_que_nao_le_o_pedido_nao_passa_do_prazo(self):
        servidor = ServidorLocal(self, lambda servidor, conexao: time.sleep(2))
        relatorio = montar_relatorio(resumo(), [])
        relatorio["avisos"] = ["x" * 900_000]
        with (
            mock.patch.object(api_client, "PRAZO_TOTAL", 0.5),
            self.assertLogs("ops_report.api_client", "WARNING"),
        ):
            inicio = time.monotonic()
            ok = enviar_relatorio(
                ConfigClienteAPI(url=servidor.url, token=TOKEN),
                relatorio,
                esperar=lambda _: None,
            )
        self.assertFalse(ok)
        self.assertLess(time.monotonic() - inicio, 1.5)

    def test_resposta_sem_fim_para_no_teto_de_bytes(self):
        for nome, inicio, bloco in (
            ("cabeçalhos", b"HTTP/1.1 201 X\r\n", b"X-A: " + b"a" * 8000 + b"\r\n"),
            ("100 Continue", b"", b"HTTP/1.1 100 Continue\r\n\r\n" * 300),
        ):
            with self.subTest(nome=nome):
                servidor = ServidorLocal(self, inundar(inicio, bloco))
                with self.assertLogs("ops_report.api_client", "WARNING") as logs:
                    ok, duracao = self.enviar(servidor.url)
                self.assertFalse(ok)
                self.assertLess(duracao, 3)
                self.assertIn("(ConnectionError, 1 tentativa(s))", logs.output[0])
                servidor.recebido_ate_o_fim()
                self.assertLess(servidor.enviados, 8 * 1024 * 1024)

    def test_leitura_acima_do_teto_vira_erro_de_conexao(self):
        nosso, deles = socket.socketpair()
        with nosso, deles:
            deles.sendall(b"a" * 20)
            leitura = api_client._LeituraLimitada(nosso, time.monotonic() + 5)
            with leitura, mock.patch.object(api_client, "MAX_BYTES_RESPOSTA", 10):
                self.assertEqual(leitura.read(10), b"a" * 10)
                with self.assertRaises(ConnectionError):
                    leitura.read(1)

    def test_corpo_do_redirecionamento_nao_e_lido(self):
        """O requests leria o corpo de um 3xx inteiro, mesmo sem segui-lo."""
        inicio = (
            b"HTTP/1.1 302 X\r\nLocation: /outro\r\nContent-Length: 99999999\r\n\r\n"
        )
        servidor = ServidorLocal(self, inundar(inicio, b"a" * 65536))
        with self.assertLogs("ops_report.api_client", "WARNING") as logs:
            ok, _ = self.enviar(servidor.url)
        self.assertFalse(ok)
        self.assertIn("(302, 1 tentativa(s))", logs.output[0])
        servidor.recebido_ate_o_fim()
        self.assertLess(servidor.enviados, 8 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

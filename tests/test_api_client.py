import io
import json
import os
import secrets
import unittest
from datetime import UTC, datetime
from unittest import mock

import requests

from ops_report import api_client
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


if __name__ == "__main__":
    unittest.main()

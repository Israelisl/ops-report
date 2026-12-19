import contextlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import abort
from flask.testing import FlaskClient

from ops_report import dono
from ops_report.config import ConfigAPI
from ops_report.web import db
from ops_report.web.__main__ import registrar_pedidos
from ops_report.web.app import MENSAGENS, create_app
from tests.test_config import TOKEN
from tests.test_web_db import PAYLOAD_SQL, relatorio
from tests.test_web_relatorio import HEALTH

CABECALHOS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


class ClienteLocal(FlaskClient):
    """Pedidos com Host localhost:5000, como chegam do servidor real.

    O cliente de teste não abre socket, então o dono da conexão é simulado:
    por padrão, o usuário que roda os testes; dono_simulado muda isso.
    """

    dono_simulado: int | None = os.getuid()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.environ_base |= {"REMOTE_PORT": "50000", "SERVER_PORT": "5000"}

    def open(self, *args, **kwargs):
        kwargs.setdefault("base_url", "http://localhost:5000")
        with mock.patch.object(dono, "uid_da_conexao", return_value=self.dono_simulado):
            return super().open(*args, **kwargs)


class BaseApp(unittest.TestCase):
    limites = {}

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.banco = pasta / "data" / "ops.db"
        self.config = ConfigAPI(token=TOKEN, banco=self.banco, **self.limites)
        self.app = create_app(self.config)
        self.app.test_client_class = ClienteLocal
        self.cliente = self.app.test_client()

    def assertErroGenerico(self, resposta, codigo: int) -> None:
        self.assertEqual(resposta.status_code, codigo)
        self.assertEqual(resposta.get_json(), {"erro": MENSAGENS[codigo]})
        self.assertNotIn(b"Traceback", resposta.data)
        self.assertNotIn(b"ops_report", resposta.data)
        self.assertNotIn(b"Werkzeug", resposta.data)


class TestPartida(unittest.TestCase):
    def test_cria_o_banco_na_partida(self):
        with tempfile.TemporaryDirectory() as pasta:
            banco = Path(pasta) / "data" / "ops.db"
            create_app(ConfigAPI(token=TOKEN, banco=banco))
            self.assertTrue(banco.is_file())

    def test_debug_desligado_e_sem_rota_estatica(self):
        with tempfile.TemporaryDirectory() as pasta:
            app = create_app(ConfigAPI(token=TOKEN, banco=Path(pasta) / "ops.db"))
        self.assertFalse(app.debug)
        self.assertNotIn("static", app.view_functions)
        self.assertEqual(app.config["MAX_CONTENT_LENGTH"], 1024 * 1024)


class TestDonoDaConexao(BaseApp):
    def test_conexao_de_outro_usuario_ou_sem_dono_da_403_generico(self):
        for simulado in (os.getuid() + 1, 0, None):
            with self.subTest(dono=simulado):
                self.cliente.dono_simulado = simulado
                for caminho in ("/health", "/v1/reports"):
                    resposta = self.cliente.get(
                        caminho, headers={"Authorization": f"Bearer {TOKEN}"}
                    )
                    self.assertErroGenerico(resposta, 403)

    def test_recusa_vem_antes_do_limite_e_nao_gasta_o_limite(self):
        self.cliente.dono_simulado = os.getuid() + 1
        for _ in range(80):
            self.assertEqual(self.cliente.get("/health").status_code, 403)
        self.cliente.dono_simulado = os.getuid()
        self.assertEqual(self.cliente.get("/health").status_code, 200)

    def test_recusa_e_registrada_sem_dado_do_pedido(self):
        self.cliente.dono_simulado = None
        with self.assertLogs("ops_report.web", "WARNING") as logs:
            self.cliente.get(f"/v1/reports?token={TOKEN}")
        self.assertNotIn(TOKEN, "\n".join(logs.output))

    def test_porta_como_int_tambem_e_lida(self):
        with mock.patch.object(
            dono, "uid_da_conexao", return_value=os.getuid()
        ) as consulta:
            resposta = FlaskClient.open(
                self.cliente,
                "/health",
                base_url="http://localhost:5000",
                environ_overrides={"REMOTE_PORT": 50001, "SERVER_PORT": 5000},
            )
        self.assertEqual(resposta.status_code, 200)
        consulta.assert_called_once_with(50001, 5000)

    def test_porta_ausente_ou_invalida_no_environ_da_403(self):
        for environ in (
            {"REMOTE_PORT": "abc"},
            {"REMOTE_PORT": ""},
            {"REMOTE_PORT": "\u0661\u0662"},
            {"REMOTE_PORT": "1" * 50},
            {"SERVER_PORT": "x"},
            {"REMOTE_PORT": True},
            {"REMOTE_PORT": 123456},
        ):
            with self.subTest(environ=environ):
                with mock.patch.object(dono, "uid_da_conexao") as consulta:
                    resposta = FlaskClient.open(
                        self.cliente,
                        "/health",
                        base_url="http://localhost:5000",
                        environ_overrides=environ,
                    )
                self.assertEqual(resposta.status_code, 403)
                consulta.assert_not_called()


class TestHost(BaseApp):
    def test_host_local_com_a_porta_configurada_e_aceito(self):
        for host in ("localhost:5000", "127.0.0.1:5000", "LOCALHOST:5000"):
            with self.subTest(host=host):
                resposta = self.cliente.get("/health", base_url=f"http://{host}")
                self.assertEqual(resposta.status_code, 200)

    def test_host_de_outro_dominio_da_400_generico_com_cabecalhos(self):
        for host in (
            "mal.test:5000",
            "127.0.0.1.mal.test:5000",
            "localhost.mal.test",
            "localhost",
            "localhost:5001",
        ):
            with self.subTest(host=host):
                resposta = self.cliente.get("/health", base_url=f"http://{host}")
                self.assertErroGenerico(resposta, 400)
                for nome, valor in CABECALHOS.items():
                    self.assertEqual(resposta.headers.get(nome), valor)

    def test_host_ipv6_da_400(self):
        for host in ("[::1]:5000", "[::ffff:127.0.0.1]:5000"):
            with self.subTest(host=host):
                resposta = self.cliente.get("/health", base_url=f"http://{host}")
                self.assertErroGenerico(resposta, 400)

    def test_host_e_conferido_antes_do_token(self):
        resposta = self.cliente.get("/v1/reports", base_url="http://mal.test:5000")
        self.assertErroGenerico(resposta, 400)

    def test_porta_configurada_muda_o_host_aceito(self):
        config = ConfigAPI(token=TOKEN, banco=self.banco, porta=8080)
        app = create_app(config)
        app.test_client_class = ClienteLocal
        cliente = app.test_client()
        self.assertEqual(
            cliente.get("/health", base_url="http://127.0.0.1:8080").status_code, 200
        )
        self.assertEqual(
            cliente.get("/health", base_url="http://127.0.0.1:5000").status_code, 400
        )


class TestHealth(BaseApp):
    def test_health_responde_so_status_sem_token(self):
        resposta = self.cliente.get("/health")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.get_json(), {"status": "ok"})

    def test_cors_desligado(self):
        resposta = self.cliente.get("/health", headers={"Origin": "http://mal.test"})
        self.assertNotIn("Access-Control-Allow-Origin", resposta.headers)


class TestErrosGenericos(BaseApp):
    def setUp(self):
        super().setUp()

        def falhar(codigo):
            if codigo == 500:
                raise RuntimeError("segredo interno /home/usuario/ops_report")
            abort(codigo)

        self.app.add_url_rule("/teste/<int:codigo>", view_func=falhar)

    def test_cada_codigo_devolve_so_a_mensagem_generica(self):
        for codigo in (400, 401, 404, 405, 409, 413, 415, 429, 500):
            with self.subTest(codigo=codigo):
                resposta = self.cliente.get(f"/teste/{codigo}")
                self.assertErroGenerico(resposta, codigo)

    def test_rota_inexistente_e_metodo_errado(self):
        self.assertErroGenerico(self.cliente.get("/nao/existe"), 404)
        self.assertErroGenerico(self.cliente.post("/health"), 405)

    def test_erro_interno_nao_vaza_mensagem_e_log_so_leva_o_tipo(self):
        with self.assertLogs("ops_report.web.app", "WARNING") as logs:
            resposta = self.cliente.get("/teste/500")
        self.assertErroGenerico(resposta, 500)
        self.assertNotIn(b"segredo", resposta.data)
        texto = "\n".join(logs.output)
        self.assertIn("RuntimeError", texto)
        self.assertNotIn("segredo", texto)

    def test_401_pede_bearer(self):
        resposta = self.cliente.get("/teste/401")
        self.assertEqual(resposta.headers["WWW-Authenticate"], "Bearer")


class TestCabecalhosDeSeguranca(BaseApp):
    def test_cabecalhos_em_200_401_404_e_500(self):
        self.app.add_url_rule(
            "/teste/<int:codigo>",
            view_func=lambda codigo: abort(codigo) if codigo != 500 else 1 / 0,
        )
        for caminho in ("/health", "/teste/401", "/nao/existe", "/teste/500"):
            resposta = self.cliente.get(caminho)
            for nome, valor in CABECALHOS.items():
                with self.subTest(caminho=caminho, cabecalho=nome):
                    self.assertEqual(resposta.headers.get(nome), valor)


AUTORIZADO = {"Authorization": f"Bearer {TOKEN}"}


class BaseReports(BaseApp):
    def enviar(self, dados=None, headers=AUTORIZADO, **kwargs):
        if dados is not None:
            kwargs.setdefault("data", json.dumps(dados))
        kwargs.setdefault("content_type", "application/json")
        return self.cliente.post("/v1/reports", headers=headers, **kwargs)

    def listar(self, consulta: str = "", headers=AUTORIZADO):
        return self.cliente.get(f"/v1/reports{consulta}", headers=headers)

    def contar(self, tabela: str) -> int:
        with contextlib.closing(sqlite3.connect(self.banco)) as conexao:
            return conexao.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


class TestPostReports(BaseReports):
    def test_relatorio_com_token_valido_e_gravado_e_aparece_na_listagem(self):
        resposta = self.enviar(relatorio())
        self.assertEqual(resposta.status_code, 201)
        self.assertEqual(resposta.get_json(), {"run_id": relatorio()["run_id"]})
        listagem = self.listar()
        self.assertEqual(listagem.status_code, 200)
        [execucao] = listagem.get_json()["execucoes"]
        self.assertEqual(execucao["run_id"], relatorio()["run_id"])
        self.assertEqual(execucao["rejeicoes_registradas"], 1)

    def test_mesmo_relatorio_duas_vezes_da_201_e_409_com_uma_linha(self):
        self.assertEqual(self.enviar(relatorio()).status_code, 201)
        self.assertErroGenerico(self.enviar(relatorio()), 409)
        self.assertEqual(self.contar("runs"), 1)
        self.assertEqual(self.contar("rejections"), 1)

    def test_payload_de_sql_e_gravado_como_texto_com_tabelas_intactas(self):
        dados = relatorio(avisos=[PAYLOAD_SQL])
        dados["rejeicoes"][0]["valor"] = PAYLOAD_SQL
        self.assertEqual(self.enviar(dados).status_code, 201)
        [execucao] = self.listar().get_json()["execucoes"]
        self.assertEqual(execucao["avisos"], [PAYLOAD_SQL])
        self.assertEqual(self.contar("runs"), 1)
        self.assertEqual(self.contar("rejections"), 1)

    def test_json_invalido_da_400(self):
        for corpo in (
            b"{",
            b"null",
            b"[]",
            b"\xff\xfe\xfa",
            b'{"run_id": NaN}',
            b'{"run_id": "a", "run_id": "b"}',
            b"[" * 200_000,
            b"1" * 5000,
        ):
            with self.subTest(corpo=corpo[:20]):
                self.assertErroGenerico(self.enviar(data=corpo), 400)
        self.assertEqual(self.contar("runs"), 0)

    def test_relatorio_fora_do_formato_da_400(self):
        dados = relatorio()
        dados["rejeicoes"][0]["valor"] = "v" * 10_000
        for invalido in (
            relatorio(extra=1),
            relatorio(run_id="../../etc/passwd"),
            relatorio(rejeicoes=relatorio()["rejeicoes"] * 1001),
            dados,
        ):
            with self.subTest():
                self.assertErroGenerico(self.enviar(invalido), 400)

    def test_inteiro_gigante_no_health_da_400(self):
        """Cabe no JSON (menos de 4300 dígitos), mas não em float."""
        for campo in ("cpu", "memoria", "disco_livre"):
            with self.subTest(campo=campo):
                dados = relatorio(health=HEALTH | {campo: 10**400})
                self.assertErroGenerico(self.enviar(dados), 400)
        self.assertEqual(self.contar("runs"), 0)

    def test_content_type_diferente_de_json_da_415(self):
        corpo = json.dumps(relatorio())
        for tipo in (None, "text/plain", "application/x-www-form-urlencoded"):
            with self.subTest(tipo=tipo):
                resposta = self.cliente.post(
                    "/v1/reports", headers=AUTORIZADO, data=corpo, content_type=tipo
                )
                self.assertErroGenerico(resposta, 415)

    def test_corpo_acima_de_1_mb_da_413(self):
        corpo = b" " * (1024 * 1024 + 1)
        self.assertErroGenerico(self.enviar(data=corpo), 413)


class TestConexaoDaRota(BaseReports):
    def test_get_le_em_mode_ro_e_post_grava_sem_poder_apagar(self):
        abertas = []
        for nome in ("conectar", "conectar_leitura", "conectar_gravacao"):
            original = getattr(db, nome)

            def rastrear(caminho, *args, nome=nome, original=original):
                abertas.append(nome)
                return original(caminho, *args)

            self.enterContext(mock.patch.object(db, nome, rastrear))
        self.assertEqual(self.enviar(relatorio()).status_code, 201)
        # conectar é a base da conexão de gravação.
        self.assertEqual(abertas, ["conectar_gravacao", "conectar"])
        abertas.clear()
        self.assertEqual(self.listar().status_code, 200)
        self.assertEqual(abertas, ["conectar_leitura"])


class TestMarcadorNoRelatorio(BaseReports):
    """O que veio do arquivo não volta na resposta nem aparece no log."""

    MARCADOR = "SEGREDO_TESTE_9831"

    def test_marcador_aceito_ou_recusado_fica_fora_de_resposta_e_log(self):
        m = self.MARCADOR
        rejeicao = {"linha": 4, "campo": "placa", "valor": m, "motivo": "x"}
        registrar_pedidos(self.app)
        casos = (
            (relatorio(rejeicoes=[rejeicao]), 201),
            (relatorio(rejeicoes=[rejeicao]), 409),
            (relatorio(run_id=m), 400),
            (relatorio(arquivo=f"../{m}"), 400),
            (relatorio(inicio=m), 400),
            (relatorio(status=m), 400),
            (relatorio(avisos=m), 400),
            (relatorio(rejeicoes=[rejeicao | {m: m}]), 400),
            (relatorio() | {m: m}, 400),
        )
        with self.assertLogs("ops_report", "DEBUG") as logs:
            respostas = [(self.enviar(dados), codigo) for dados, codigo in casos]
            respostas.append((self.enviar(data=f'{{"{m}"'), 400))
            respostas.append((self.enviar(relatorio(), query_string={"t": m}), 409))
            respostas.append((self.listar(f"?limite={m}"), 400))
            respostas.append((self.listar(), 200))
        for numero, (resposta, codigo) in enumerate(respostas):
            with self.subTest(numero=numero):
                self.assertEqual(resposta.status_code, codigo)
                self.assertNotIn(m, resposta.get_data(as_text=True))
        self.assertNotIn(m, "\n".join(logs.output))


class TestToken(BaseReports):
    def test_sem_token_ou_com_token_invalido_da_401(self):
        for headers in (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer "},
            {"Authorization": TOKEN},
            {"Authorization": f"Basic {TOKEN}"},
            {"Authorization": f"Bearer {TOKEN}x"},
            {"Authorization": f"Bearer {TOKEN[:-1]}"},
            {"Authorization": f"Bearer  {TOKEN}"},
            {"X-Token": TOKEN},
        ):
            with self.subTest(headers=headers):
                self.assertErroGenerico(self.enviar(relatorio(), headers=headers), 401)
                self.assertErroGenerico(self.listar(headers=headers), 401)
        self.assertEqual(self.contar("runs"), 0)

    def test_token_com_acento_no_cabecalho_da_401_e_nao_500(self):
        headers = {"Authorization": f"Bearer {TOKEN[:-1]}\u00e9"}
        self.assertErroGenerico(self.listar(headers=headers), 401)

    def test_token_na_url_da_401(self):
        for consulta in (f"?token={TOKEN}", f"?access_token={TOKEN}"):
            with self.subTest(consulta=consulta[:8]):
                self.assertErroGenerico(self.listar(consulta, headers={}), 401)

    def test_401_vem_antes_de_ler_o_corpo(self):
        resposta = self.enviar(data=b"{", headers={}, content_type="text/plain")
        self.assertErroGenerico(resposta, 401)

    def test_token_nunca_vai_para_o_log(self):
        quase = TOKEN[:-1] + "Z"
        with self.assertLogs("ops_report.web", "INFO") as logs:
            self.listar(headers={"Authorization": f"Bearer {quase}"})
            self.enviar(relatorio(run_id="x"))
        texto = "\n".join(logs.output)
        self.assertNotIn(quase, texto)
        self.assertNotIn(TOKEN, texto)


class TestGetReports(BaseReports):
    def test_lista_paginada_mais_recente_primeiro(self):
        ids = [f"20261218T10000{i}Z-0123abcd" for i in range(3)]
        for run_id in ids:
            self.assertEqual(self.enviar(relatorio(run_id)).status_code, 201)
        primeira = self.listar("?limite=2").get_json()
        self.assertEqual([e["run_id"] for e in primeira["execucoes"]], ids[:0:-1])
        self.assertEqual((primeira["pagina"], primeira["proxima"]), (1, 2))
        segunda = self.listar("?limite=2&pagina=2").get_json()
        self.assertEqual([e["run_id"] for e in segunda["execucoes"]], [ids[0]])
        self.assertIsNone(segunda["proxima"])

    def test_limite_e_pagina_fora_da_faixa_dao_400(self):
        for consulta in (
            "?limite=0",
            "?limite=101",
            "?limite=abc",
            "?limite=-1",
            "?limite=1e2",
            "?pagina=0",
            "?pagina=100001",
            "?limite=\u0661",
        ):
            with self.subTest(consulta=consulta):
                self.assertErroGenerico(self.listar(consulta), 400)

    def test_listagem_vazia(self):
        self.assertEqual(
            self.listar().get_json(),
            {"execucoes": [], "pagina": 1, "limite": 20, "proxima": None},
        )

    def test_cabecalhos_de_seguranca_na_api(self):
        resposta = self.listar()
        for nome, valor in CABECALHOS.items():
            with self.subTest(cabecalho=nome):
                self.assertEqual(resposta.headers.get(nome), valor)


class TestLimiteGeral(BaseReports):
    limites = {"limite_geral": "3 per minute"}

    def test_passar_do_limite_devolve_429_generico_com_cabecalhos(self):
        for _ in range(3):
            self.assertEqual(self.cliente.get("/health").status_code, 200)
        resposta = self.cliente.get("/health")
        self.assertErroGenerico(resposta, 429)
        self.assertEqual(resposta.headers["X-Frame-Options"], "DENY")

    def test_limite_vale_tambem_para_a_api(self):
        for _ in range(3):
            self.assertEqual(self.listar().status_code, 200)
        self.assertErroGenerico(self.listar(), 429)


class TestLimite401(BaseReports):
    limites = {"limite_geral": "100 per minute", "limite_401": "2 per minute"}

    def test_respostas_401_tem_limite_menor(self):
        errado = {"Authorization": f"Bearer {TOKEN[:-1]}Z"}
        for _ in range(5):
            self.assertEqual(self.listar().status_code, 200)
        for _ in range(2):
            self.assertErroGenerico(self.listar(headers=errado), 401)
        self.assertErroGenerico(self.listar(headers=errado), 429)


if __name__ == "__main__":
    unittest.main()

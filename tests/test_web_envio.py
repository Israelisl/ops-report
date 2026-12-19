import contextlib
import dataclasses
import hashlib
import http.client
import io
import json
import re
import shutil
import socket
import sqlite3
import subprocess  # nosec B404
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import waitress

from ops_report.config import ConfigAPI
from ops_report.models import VALOR_OCULTO
from ops_report.validation import COLUNAS, MAX_REGISTROS
from ops_report.web import db, envio
from ops_report.web.__main__ import AJUSTES
from ops_report.web.app import MAX_CORPO, create_app
from ops_report.web.envio import (
    FORMULARIO_INVALIDO,
    GRANDE_DEMAIS,
    MAX_CAMPO_FORMULARIO,
    MAX_CORPO_ENVIO,
    MAX_CSV,
    VALIDADE_TOKEN,
    EnvioRecusado,
    da_propria_pagina,
    gerar_token,
    hash_do_conteudo,
    ler_formulario,
    token_valido,
)
from tests.test_config import SEGREDO_PAINEL, SENHA_PAINEL, TOKEN
from tests.test_invariantes import REGRAS_DE_INTERFACE, SCRIPT_LOCAL
from tests.test_web_app import CABECALHOS, ClienteLocal
from tests.test_web_db import relatorio, run_id
from tests.test_web_painel import CERTA, BasePainel

SEPARADOR = "----separador"
TIPO = f"multipart/form-data; boundary={SEPARADOR}"


def parte(
    nome: str, conteudo: bytes, arquivo: str | None = None, extra: str = ""
) -> bytes:
    cabecalho = f'Content-Disposition: form-data; name="{nome}"'
    if arquivo is not None:
        cabecalho += f'; filename="{arquivo}"\r\nContent-Type: text/csv'
    return f"--{SEPARADOR}\r\n{cabecalho}{extra}\r\n\r\n".encode() + conteudo + b"\r\n"


def corpo(*partes: bytes) -> bytes:
    return b"".join(partes) + f"--{SEPARADOR}--\r\n".encode()


def formulario(conteudo: bytes, token: str = "t", nome: str = "entregas.csv") -> bytes:
    return corpo(parte("token", token.encode()), parte("arquivo", conteudo, nome))


def environ(dados: bytes, tipo: str = TIPO) -> dict:
    return {
        "REQUEST_METHOD": "POST",
        "CONTENT_TYPE": tipo,
        "CONTENT_LENGTH": str(len(dados)),
        "wsgi.input": io.BytesIO(dados),
    }


class TestLerFormulario(unittest.TestCase):
    def assertRecusado(self, dados: bytes, codigo: int, tipo: str = TIPO) -> None:
        with self.assertRaises(EnvioRecusado) as contexto:
            ler_formulario(environ(dados, tipo))
        self.assertEqual(contexto.exception.codigo, codigo)
        mensagem = FORMULARIO_INVALIDO if codigo == 400 else GRANDE_DEMAIS
        self.assertEqual(contexto.exception.mensagem, mensagem)

    def test_token_e_arquivo_chegam_como_enviados(self):
        lido = ler_formulario(environ(formulario(b"a\r\nb\n\xff", "abc")))
        self.assertEqual(
            (lido.token, lido.nome, lido.conteudo),
            ("abc", "entregas.csv", b"a\r\nb\n\xff"),
        )

    def test_csv_no_teto_passa_e_um_byte_a_mais_da_413(self):
        self.assertEqual(
            len(ler_formulario(environ(formulario(b"x" * MAX_CSV))).conteudo), MAX_CSV
        )
        self.assertRecusado(formulario(b"x" * (MAX_CSV + 1)), 413)

    def test_corpo_acima_do_teto_da_413_sem_ser_lido(self):
        dados = environ(b"")
        dados["CONTENT_LENGTH"] = str(MAX_CORPO_ENVIO + 1)
        dados["wsgi.input"] = mock.Mock(read=mock.Mock(side_effect=AssertionError))
        with self.assertRaises(EnvioRecusado) as contexto:
            ler_formulario(dados)
        self.assertEqual(contexto.exception.codigo, 413)

    def test_partes_demais_sao_recusadas(self):
        token, arquivo = parte("token", b"t"), parte("arquivo", b"x", "a.csv")
        for nome, dados in {
            "arquivo extra": corpo(token, arquivo, parte("outro", b"x", "b.csv")),
            "campo extra": corpo(token, arquivo, parte("outro", b"x")),
            "mil partes": corpo(*[parte("token", b"t")] * 1000),
        }.items():
            with self.subTest(nome):
                self.assertRecusado(dados, 413)

    def test_campo_ou_cabecalho_enorme_e_recusado(self):
        enorme = b"t" * (MAX_CAMPO_FORMULARIO + 1)
        arquivo = parte("arquivo", b"x", "a.csv")
        for nome, dados in {
            "campo": corpo(parte("token", enorme), arquivo),
            "nome do arquivo": corpo(
                parte("token", b"t"), parte("arquivo", b"x", enorme.decode())
            ),
            "cabeçalho": corpo(
                parte("token", b"t", extra="\r\nX-A: " + enorme.decode()), arquivo
            ),
        }.items():
            with self.subTest(nome):
                self.assertRecusado(dados, 413)

    def test_formulario_fora_do_formato_e_recusado(self):
        token, arquivo = parte("token", b"t"), parte("arquivo", b"x", "a.csv")
        for nome, dados in {
            "sem token": corpo(arquivo),
            "sem arquivo": corpo(token),
            "dois arquivos": corpo(arquivo, arquivo),
            "dois tokens": corpo(token, token),
            "arquivo como campo": corpo(token, parte("arquivo", b"x")),
            "token como arquivo": corpo(parte("token", b"t", "t"), arquivo),
            "outro nome": corpo(token, parte("outro", b"x", "a.csv")),
            "cortado": formulario(b"x" * 100)[:-60],
            "vazio": b"",
            "sem content-disposition": f"--{SEPARADOR}\r\nX: 1\r\n\r\nx\r\n".encode(),
            "cabeçalho fora de utf-8": formulario(b"x").replace(b"entregas", b"\xff"),
        }.items():
            with self.subTest(nome):
                self.assertRecusado(dados, 400)

    def test_outro_tipo_de_corpo_ou_separador_invalido_e_recusado(self):
        for tipo in (
            "",
            "application/x-www-form-urlencoded",
            "text/csv",
            "multipart/form-data",
            "multipart/form-data; boundary=\u00e9",
        ):
            with self.subTest(tipo=tipo):
                self.assertRecusado(formulario(b"x"), 400, tipo)

    def test_arquivo_grande_nao_vai_para_o_disco(self):
        with mock.patch("tempfile.SpooledTemporaryFile", side_effect=AssertionError):
            ler_formulario(environ(formulario(b"x" * MAX_CSV)))
        self.assertIsInstance(envio._na_memoria(filename="a"), io.BytesIO)


class TestToken(unittest.TestCase):
    AGORA = 1_800_000_000.7

    def valido(self, token: str, depois: int = 0) -> bool:
        return token_valido(token, SEGREDO_PAINEL, self.AGORA + depois)

    def test_vale_so_dentro_da_janela(self):
        token = gerar_token(SEGREDO_PAINEL, self.AGORA)
        for depois, esperado in (
            (0, True),
            (VALIDADE_TOKEN, True),
            (VALIDADE_TOKEN + 1, False),
            (-1, False),
        ):
            with self.subTest(depois=depois):
                self.assertIs(self.valido(token, depois), esperado)

    def test_outra_acao_outro_segredo_ou_adulterado_nao_vale(self):
        token = gerar_token(SEGREDO_PAINEL, self.AGORA)
        emitido, _, assinatura = token.partition(".")
        for nome, ruim in {
            "outra ação": gerar_token(SEGREDO_PAINEL, self.AGORA, "outra"),
            "outro segredo": gerar_token(SEGREDO_PAINEL[::-1], self.AGORA),
            "outro horário": f"{int(emitido) - 1}.{assinatura}",
            "assinatura trocada": f"{emitido}.{assinatura[::-1]}",
            "vazio": "",
            "só o horário": f"{emitido}.",
            "fim de linha": token + "\n",
            "fora do ascii": "\u0661." + assinatura,
            "enorme": "1" * 10_000 + "." + assinatura,
        }.items():
            with self.subTest(nome):
                self.assertIs(self.valido(ruim), False)

    def test_segredo_nao_aparece_no_token(self):
        self.assertNotIn(SEGREDO_PAINEL, gerar_token(SEGREDO_PAINEL, self.AGORA))


class TestOrigem(unittest.TestCase):
    ORIGEM = "http://127.0.0.1:5000"

    def test_so_a_origem_da_configuracao_passa(self):
        for cabecalhos, esperado in (
            ({"Origin": self.ORIGEM}, True),
            ({"Origin": self.ORIGEM, "Sec-Fetch-Site": "same-origin"}, True),
            ({}, False),
            ({"Sec-Fetch-Site": "same-origin"}, False),
            ({"Origin": "null"}, False),
            ({"Origin": ""}, False),
            ({"Origin": "https://site.test"}, False),
            ({"Origin": "http://127.0.0.1:5001"}, False),
            ({"Origin": "https://127.0.0.1:5000"}, False),
            ({"Origin": "http://localhost:5000", "Host": "localhost:5000"}, False),
            ({"Origin": f"{self.ORIGEM},{self.ORIGEM}"}, False),
            ({"Origin": self.ORIGEM, "Sec-Fetch-Site": "cross-site"}, False),
            ({"Origin": self.ORIGEM, "Sec-Fetch-Site": "same-site"}, False),
            ({"Origin": self.ORIGEM, "Sec-Fetch-Site": "none"}, False),
            ({"Origin": self.ORIGEM, "Sec-Fetch-Site": ""}, False),
        ):
            with self.subTest(cabecalhos=cabecalhos):
                self.assertIs(da_propria_pagina(cabecalhos, self.ORIGEM), esperado)


class TestHashDoConteudo(unittest.TestCase):
    BASE = "id,data\n1, São Paulo\n2,x\n".encode()

    def test_bom_fim_de_linha_e_linhas_vazias_finais_nao_mudam_o_hash(self):
        esperado = hashlib.sha256(self.BASE[:-1]).hexdigest()
        for nome, variante in {
            "igual": self.BASE,
            "bom": b"\xef\xbb\xbf" + self.BASE,
            "crlf": self.BASE.replace(b"\n", b"\r\n"),
            "cr": self.BASE.replace(b"\n", b"\r"),
            "bom e crlf": b"\xef\xbb\xbf" + self.BASE.replace(b"\n", b"\r\n"),
            "linhas vazias no fim": self.BASE + b"\r\n\n\r",
            "sem fim de linha": self.BASE[:-1],
        }.items():
            with self.subTest(nome):
                self.assertEqual(hash_do_conteudo(variante), esperado)

    def test_qualquer_outra_diferenca_muda_o_hash(self):
        variantes = {
            self.BASE,
            self.BASE.replace(b"1", b"3"),
            self.BASE.replace(b", ", b","),
            self.BASE.replace(b"id,data", b"data,id"),
            self.BASE.replace(b"\n2", b"\n\n2"),
            self.BASE.decode().encode("latin-1"),
            b"\n" + self.BASE,
            self.BASE[:-1] + b" \n",
            b"\xef\xbb\xbf" * 2 + self.BASE,
        }
        self.assertEqual(len({hash_do_conteudo(v) for v in variantes}), 9)


ENVIAR = "/painel/enviar"
ORIGEM = "http://127.0.0.1:5000"
CSP = "Content-Security-Policy"
# Escrita por extenso: mudar a política exige mudar este teste.
CSP_DO_ENVIO = (
    "default-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
    "script-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


EXEMPLOS = Path(__file__).resolve().parent.parent / "exemplos"
CABECALHO_CSV = ",".join(COLUNAS)
BOA = (
    "1,2026-12-01,ABC1D23,Ana Souza,Campinas,Santos,100000001,1000.00,250.00,pendente,"
)
CSV = f"{CABECALHO_CSV}\n{BOA}\n".encode()
HOSTIL = "<script>alert(1)</script>"


def conteudo_do_banco(banco: Path) -> list[str]:
    with contextlib.closing(db.conectar(banco)) as conexao:
        return list(conexao.iterdump())


def cabecalhos(**mudancas) -> dict:
    """Os que o navegador manda; None tira o cabeçalho."""
    todos = CERTA | {
        "Origin": ORIGEM,
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": TIPO,
    }
    todos |= {nome.replace("_", "-"): valor for nome, valor in mudancas.items()}
    return {nome: valor for nome, valor in todos.items() if valor is not None}


class BaseEnvio(BasePainel):
    limites = BasePainel.limites | {"limite_envio": "1000 per minute"}

    def enviar(self, conteudo=CSV, nome="entregas.csv", token=None, **mudancas):
        token = gerar_token(SEGREDO_PAINEL, time.time()) if token is None else token
        return self.cliente.post(
            ENVIAR,
            data=formulario(conteudo, token, nome),
            headers=cabecalhos(**mudancas),
            base_url=ORIGEM,
        )

    def total(self) -> int:
        with contextlib.closing(db.conectar_leitura(self.banco)) as conexao:
            return db.resumir_execucoes(conexao)["total"]

    def abrir(self, **kwargs):
        kwargs = {"headers": CERTA, "base_url": ORIGEM} | kwargs
        return self.cliente.get(ENVIAR, **kwargs)


class TestPaginaDeEnvio(BaseEnvio):
    def test_pagina_traz_o_formulario_com_token_valido(self):
        resposta = self.abrir()
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertIn('method="post" action="/painel/enviar"', html)
        self.assertIn('enctype="multipart/form-data"', html)
        token = re.search(r'name="token" value="([^"]+)"', html)[1]
        self.assertTrue(token_valido(token, SEGREDO_PAINEL, time.time()))
        self.assertNotIn(SEGREDO_PAINEL, html)
        self.assertNotIn(SENHA_PAINEL, html)

    def test_so_esta_resposta_libera_o_envio_e_mantem_o_resto(self):
        resposta = self.abrir()
        self.assertEqual(resposta.headers["Content-Security-Policy"], CSP_DO_ENVIO)
        self.assertEqual(resposta.headers["Referrer-Policy"], "same-origin")
        for nome in ("X-Frame-Options", "Cache-Control", "X-Content-Type-Options"):
            self.assertEqual(resposta.headers[nome], CABECALHOS[nome])
        # Logo depois, no mesmo app, as outras páginas seguem fechadas.
        for caminho in ("/painel/", "/painel/sair", "/painel/nada"):
            with self.subTest(caminho=caminho):
                outra = self.get(caminho)
                self.assertIn("form-action 'none'", outra.headers[CSP])
                self.assertEqual(outra.headers["Referrer-Policy"], "no-referrer")

    def test_exige_a_senha_e_o_host_do_painel(self):
        sem_senha = self.abrir(headers={})
        self.assertPaginaGenerica(sem_senha, 401)
        self.assertIn("form-action 'none'", sem_senha.headers[CSP])
        self.assertEqual(self.abrir(base_url="http://site.test").status_code, 400)

    def test_por_localhost_vai_para_a_origem_da_configuracao(self):
        resposta = self.abrir(base_url="http://localhost:5000")
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual(resposta.headers["Location"], ORIGEM + ENVIAR)

    def test_todas_as_paginas_tem_o_link(self):
        self.assertIn(f'href="{ENVIAR}"', self.get().get_data(as_text=True))


class TestReceberCsv(BaseEnvio):
    def test_exemplos_criam_execucao_que_aparece_com_o_nome_do_arquivo(self):
        for numero, caminho in enumerate(sorted(EXEMPLOS.glob("*.csv")), 1):
            with self.subTest(caminho.name):
                resposta = self.enviar(caminho.read_bytes(), caminho.name)
                self.assertEqual(resposta.status_code, 303)
                detalhe = self.get(resposta.headers["Location"])
                self.assertEqual(detalhe.status_code, 200)
                self.assertIn(caminho.name, detalhe.get_data(as_text=True))
                self.assertIn(caminho.name, self.get().get_data(as_text=True))
                self.assertEqual(self.total(), numero)

    def test_contagens_e_status_seguem_as_regras_da_cli(self):
        linhas = [BOA, "2,x", BOA.replace("1,", "3,", 1).replace("Ana", "A\0"), BOA]
        self.enviar("\n".join([CABECALHO_CSV, *linhas]).encode())
        with contextlib.closing(db.conectar_leitura(self.banco)) as conexao:
            [execucao] = db.listar_execucoes(conexao, 10, 0)
        self.assertEqual(execucao["status"], "concluido_com_rejeicoes")
        esperadas = {"entregas": 4, "validas": 1, "rejeitadas": 2, "falhas_tecnicas": 1}
        self.assertEqual(execucao["contagens"], execucao["contagens"] | esperadas)

    def test_reenvio_com_bom_e_crlf_aponta_a_execucao_original(self):
        original = self.enviar().headers["Location"]
        for conteudo in (CSV, b"\xef\xbb\xbf" + CSV.replace(b"\n", b"\r\n")):
            resposta = self.enviar(conteudo, "outro-nome.csv")
            self.assertEqual(resposta.status_code, 409)
            html = resposta.get_data(as_text=True)
            self.assertIn(envio.CONTEUDO_REPETIDO, html)
            self.assertIn(f'href="{original}"', html)
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.enviar(CSV.replace(b"Ana", b"Eva")).status_code, 303)

    def test_original_adulterado_no_banco_nao_vira_link(self):
        erro = db.ConteudoRepetido(f'"{HOSTIL}')
        with mock.patch.object(db, "gravar_envio", side_effect=erro):
            resposta = self.enviar()
        self.assertEqual(resposta.status_code, 409)
        html = resposta.get_data(as_text=True)
        self.assertIn(envio.CONTEUDO_REPETIDO, html)
        self.assertNotIn("Abrir a execução original", html)

    def test_arquivo_hostil_e_recusado_sem_mostrar_o_conteudo(self):
        for nome, conteudo, trecho in (
            ("coluna", CSV.replace(b"placa", HOSTIL.encode()), "coluna esperada placa"),
            ("repetida", CSV.replace(b"data", b"id"), "coluna esperada data"),
            ("a mais", CSV.replace(b"comprovante", b"comprovante,x", 1), "linha 1"),
            ("vazio", b"", "coluna esperada id"),
            ("binário", bytes(range(256)) * 10, "linha 1"),
            ("registros", CSV + b"x\n" * MAX_REGISTROS, "acima de 5000 registros"),
        ):
            with self.subTest(nome):
                resposta = self.enviar(conteudo)
                self.assertEqual(resposta.status_code, 400)
                html = resposta.get_data(as_text=True)
                self.assertIn("CSV recusado:", html)
                self.assertIn(trecho, html)
                self.assertNotIn("alert(1)", html)
        self.assertEqual(self.total(), 0)

    def test_linha_hostil_vira_rejeicao_com_o_conteudo_oculto(self):
        conteudo = CSV.replace(b"Ana Souza", HOSTIL.encode())
        detalhe = self.get(self.enviar(conteudo).headers["Location"])
        html = detalhe.get_data(as_text=True)
        self.assertIn(VALOR_OCULTO, html)
        self.assertNotIn("alert(1)", html)

    def test_nome_fora_do_formato_e_recusado_sem_ser_repetido(self):
        for nome in (HOSTIL, "../x.csv", "a b.csv", "x.txt", "", "a" * 61 + ".csv"):
            with self.subTest(nome=nome):
                resposta = self.enviar(nome=nome)
                self.assertEqual(resposta.status_code, 400)
                html = resposta.get_data(as_text=True)
                self.assertIn(envio.NOME_INVALIDO, html)
                self.assertNotIn("alert(1)", html)
        self.assertEqual(self.total(), 0)

    def test_recusa_de_csrf_da_403_e_o_banco_nao_muda(self):
        self.enviar()
        antes = conteudo_do_banco(self.banco)
        agora = time.time()
        novo = CSV.replace(b"Ana", b"Eva")
        for nome, mudancas in {
            "sem token": {"token": ""},
            "expirado": {
                "token": gerar_token(SEGREDO_PAINEL, agora - VALIDADE_TOKEN - 5)
            },
            "de outra ação": {"token": gerar_token(SEGREDO_PAINEL, agora, "outra")},
            "sem Origin": {"Origin": None},
            "origem externa": {"Origin": "https://site.test"},
            "origem null": {"Origin": "null"},
            "outro site": {"Sec_Fetch_Site": "cross-site"},
        }.items():
            with self.subTest(nome):
                resposta = self.enviar(novo, **mudancas)
                self.assertPaginaGenerica(resposta, 403)
                self.assertNotIn("<form", resposta.get_data(as_text=True))
                self.assertIn("form-action 'none'", resposta.headers[CSP])
        self.assertEqual(conteudo_do_banco(self.banco), antes)

    def test_get_com_os_dados_do_formulario_nao_grava(self):
        antes = conteudo_do_banco(self.banco)
        token = gerar_token(SEGREDO_PAINEL, time.time())
        resposta = self.cliente.get(
            f"{ENVIAR}?token={token}",
            data=formulario(CSV, token),
            headers=cabecalhos(),
            base_url=ORIGEM,
        )
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(conteudo_do_banco(self.banco), antes)

    def test_outra_origem_e_recusada_antes_de_ler_o_corpo(self):
        with mock.patch.object(envio, "ler_formulario", side_effect=AssertionError):
            self.assertEqual(self.enviar(Origin="null").status_code, 403)

    def test_sem_a_senha_da_401_sem_ler_o_corpo(self):
        with mock.patch.object(envio, "ler_formulario", side_effect=AssertionError):
            self.assertPaginaGenerica(self.enviar(Authorization=None), 401)

    def test_no_teto_recusa_e_diz_como_recriar_a_demonstracao(self):
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            db.substituir_historico(
                conexao, [relatorio(run_id(n)) for n in range(db.MAX_EXECUCOES_ENVIO)]
            )
        resposta = self.enviar()
        self.assertEqual(resposta.status_code, 409)
        self.assertIn("python -m ops_report.web.demo", resposta.get_data(as_text=True))
        self.assertEqual(self.total(), 200)

    def test_erro_do_banco_que_nao_e_ocupado_da_500_generico(self):
        falha = sqlite3.OperationalError("disk I/O error em /home/x/ops.db")
        with mock.patch.object(db, "gravar_envio", side_effect=falha):
            self.assertPaginaGenerica(self.enviar(), 500)
        # O Lock foi solto: o próximo envio passa.
        self.assertEqual(self.enviar().status_code, 303)

    def test_log_do_envio_nao_leva_nome_conteudo_nem_token(self):
        token = gerar_token(SEGREDO_PAINEL, time.time())
        with self.assertLogs("ops_report.web", "INFO") as logs:
            self.enviar(token=token)
            self.enviar(nome=f"{HOSTIL}.csv", token=token)
            self.enviar(CSV.replace(b"placa", HOSTIL.encode()), token=token)
        texto = "\n".join(logs.output)
        self.assertIn("envio gravado: run_id=", texto)
        self.assertIn("envio recusado: código 400", texto)
        for segredo in ("alert(1)", token, SEGREDO_PAINEL, SENHA_PAINEL):
            self.assertNotIn(segredo, texto)

    def test_outros_metodos_dao_405(self):
        for metodo in ("put", "delete", "patch"):
            with self.subTest(metodo=metodo):
                resposta = getattr(self.cliente, metodo)(ENVIAR, headers=CERTA)
                self.assertPaginaGenerica(resposta, 405)


# DOM mínimo: só o que o envio.js usa. Devolve o botão depois de cada evento.
NAVEGADOR_FALSO = r"""
const fs = require("node:fs"), vm = require("node:vm");
const ouvintes = {}, botao = { disabled: false, textContent: "Enviar" };
const ouvir = (n, f) => { (ouvintes[n] ??= []).push(f); };
const formulario = { addEventListener: ouvir };
const elementos = process.argv[3] === "sem" ? {} : { envio: formulario, "envio-botao": botao };
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), {
  document: { getElementById: (id) => elementos[id] ?? null, addEventListener: ouvir },
  window: { addEventListener: ouvir },
});
const saida = ["DOMContentLoaded", "pageshow", "submit", "pageshow"].map((n) => {
  (ouvintes[n] ?? []).forEach((f) => f({}));
  return [botao.disabled, botao.textContent];
});
console.log(JSON.stringify(saida));
"""


class TestScriptDeEnvio(BaseEnvio):
    def test_script_so_na_pagina_de_envio_e_interface_dentro_das_regras(self):
        script = '<script src="/painel/static/js/envio.js"></script>'
        for resposta in (self.abrir(), self.enviar(b"")):
            html = resposta.get_data(as_text=True)
            self.assertEqual(html.count(script), 1)
            html = SCRIPT_LOCAL.sub("", html)
            for padrao, regra in REGRAS_DE_INTERFACE:
                with self.subTest(codigo=resposta.status_code, regra=regra):
                    self.assertNotRegex(html, padrao)
        self.assertNotIn("envio.js", self.get().get_data(as_text=True))

    def test_campo_de_arquivo_nao_alarga_a_pagina_no_celular(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        # Coluna automática cresceria até a largura natural do campo.
        self.assertRegex(css, r"\.envio \{[^}]*minmax\(0, 1fr\)")
        self.assertRegex(css, r'\.envio input\[type="file"\] \{[^}]*max-width: 100%')

    @unittest.skipUnless(shutil.which("node"), "precisa do Node para rodar o envio.js")
    def test_botao_desliga_no_envio_e_volta_com_a_pagina(self):
        js = Path(envio.__file__).parent / "static" / "js" / "envio.js"
        ligado, desligado = [False, "Enviar"], [True, "Enviando\u2026"]
        for pagina, esperado in (
            ("com", [ligado, ligado, desligado, ligado]),
            ("sem", [ligado] * 4),
        ):
            with self.subTest(pagina=pagina):
                saida = subprocess.run(  # nosec B603 B607
                    ["node", "-", str(js), pagina],
                    input=NAVEGADOR_FALSO,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                self.assertEqual(json.loads(saida.stdout), esperado)


class TestLimiteDeEnvios(BaseEnvio):
    limites = BasePainel.limites

    def test_sexto_envio_do_minuto_da_429_e_o_painel_segue(self):
        codigos = [self.enviar(b"", "x.csv").status_code for _ in range(5)]
        self.assertEqual(codigos, [400] * 5)
        resposta = self.enviar()
        self.assertEqual(resposta.status_code, 429)
        self.assertIn(envio.MUITOS_ENVIOS, resposta.get_data(as_text=True))
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.abrir().status_code, 200)

    def test_pedido_de_outro_site_nao_gasta_o_limite(self):
        for _ in range(10):
            self.assertEqual(self.enviar(Origin="https://site.test").status_code, 403)
        self.assertEqual(self.enviar().status_code, 303)

    def test_senha_errada_no_envio_conta_no_limite_de_401(self):
        self.app = create_app(
            dataclasses.replace(self.config, limite_401_painel="5 per minute")
        )
        self.app.test_client_class = ClienteLocal
        self.cliente = self.app.test_client()
        codigos = [
            self.enviar(Authorization="Basic eDp4").status_code for _ in range(7)
        ]
        self.assertEqual(codigos[:5], [401] * 5)
        self.assertEqual(codigos[-1], 429)


class TestEnvioNoServidorReal(unittest.TestCase):
    """waitress de verdade, com os AJUSTES da partida: socket, corpo e threads."""

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with socket.socket() as livre:
            livre.bind(("127.0.0.1", 0))
            self.porta = livre.getsockname()[1]
        self.banco = pasta / "data" / "ops.db"
        self.config = ConfigAPI(
            token=TOKEN,
            banco=self.banco,
            senha_painel=SENHA_PAINEL,
            segredo_painel=SEGREDO_PAINEL,
            porta=self.porta,
            limite_envio="1000 per minute",
        )
        servidor = waitress.create_server(
            create_app(self.config), host="127.0.0.1", port=self.porta, **AJUSTES
        )
        threading.Thread(target=servidor.run, daemon=True).start()
        self.addCleanup(servidor.close)

    def pedir(self, caminho: str, dados: bytes, headers: dict, chunked: bool = False):
        """(código, cabeçalhos, corpo); em chunked, sem Content-Length."""
        conexao = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        bloco = 32 * 1024
        corpo_enviado = (
            (dados[i : i + bloco] for i in range(0, len(dados), bloco))
            if chunked
            else dados
        )
        if chunked:
            headers = headers | {"Transfer-Encoding": "chunked"}
        with contextlib.closing(conexao):
            # O servidor pode responder 413 e fechar antes de ler o corpo todo.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                conexao.request(
                    "POST", caminho, corpo_enviado, headers, encode_chunked=chunked
                )
            resposta = conexao.getresponse()
            return resposta.status, resposta.headers, resposta.read()

    def enviar(self, conteudo: bytes = CSV, chunked: bool = False):
        token = gerar_token(SEGREDO_PAINEL, time.time())
        headers = cabecalhos(Origin=self.config.origem)
        return self.pedir(ENVIAR, formulario(conteudo, token), headers, chunked)

    def total(self) -> int:
        with contextlib.closing(db.conectar_leitura(self.banco)) as conexao:
            return db.resumir_execucoes(conexao)["total"]

    def test_csv_de_1_mib_passa_e_um_byte_a_mais_da_413_tambem_em_chunked(self):
        for chunked in (False, True):
            with self.subTest(chunked=chunked):
                # Conteúdo diferente em cada volta, completado com linhas vazias.
                base = CSV.replace(b"Ana", b"Eva") if chunked else CSV
                no_teto = base.ljust(MAX_CSV, b"\n")
                self.assertEqual(self.enviar(no_teto + b"\n", chunked)[0], 413)
                self.assertEqual(self.enviar(no_teto, chunked)[0], 303)
        self.assertEqual(self.total(), 2)

    def test_corpo_acima_do_teto_do_servidor_da_413(self):
        for chunked in (False, True):
            with self.subTest(chunked=chunked):
                codigo, _, corpo_lido = self.enviar(b"x" * (2 * MAX_CSV), chunked)
                self.assertEqual(codigo, 413)
                self.assertNotIn(b"Traceback", corpo_lido)
        self.assertEqual(self.total(), 0)

    def test_teto_da_api_continua_em_1_mib(self):
        headers = {
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
            "Host": f"127.0.0.1:{self.porta}",
        }
        for tamanho, codigo in ((MAX_CORPO, 400), (MAX_CORPO + 1, 413)):
            for chunked in (False, True):
                with self.subTest(tamanho=tamanho, chunked=chunked):
                    resposta = self.pedir(
                        "/v1/reports", b" " * tamanho, headers, chunked
                    )
                    self.assertEqual(resposta[0], codigo)

    def test_quatro_envios_simultaneos_deixam_uma_execucao(self):
        largada, codigos = threading.Barrier(4), []

        def um():
            largada.wait(5)
            codigos.append(self.enviar()[0])

        threads = [threading.Thread(target=um) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        self.assertEqual(codigos.count(303), 1, codigos)
        self.assertLessEqual(set(codigos), {303, 409, 503})
        self.assertEqual(len(codigos), 4)
        self.assertEqual(self.total(), 1)

    def test_envio_preso_nao_ocupa_as_outras_threads(self):
        dentro, soltar, codigos = threading.Event(), threading.Event(), []
        self.addCleanup(soltar.set)
        original = envio.montar_execucao

        def preso(nome, conteudo):
            dentro.set()
            soltar.wait(10)
            return original(nome, conteudo)

        with mock.patch.object(envio, "montar_execucao", preso):
            primeiro = threading.Thread(target=lambda: codigos.append(self.enviar()[0]))
            primeiro.start()
            self.assertTrue(dentro.wait(5))
            codigo, _, html = self.enviar(CSV.replace(b"Ana", b"Eva"))
            self.assertEqual(codigo, 503)
            self.assertIn(envio.ENVIO_EM_ANDAMENTO, html.decode())
            soltar.set()
            primeiro.join(10)
        self.assertEqual(codigos, [303])

    def test_banco_ocupado_por_outra_gravacao_da_503_e_depois_passa(self):
        with contextlib.closing(db.conectar(self.banco)) as outra:
            outra.execute("BEGIN IMMEDIATE")
            comeco = time.monotonic()
            codigo, _, html = self.enviar()
            demora = time.monotonic() - comeco
            outra.execute("ROLLBACK")
        self.assertEqual(codigo, 503)
        self.assertIn(envio.BANCO_OCUPADO, html.decode())
        self.assertNotIn("locked", html.decode())
        self.assertLess(demora, 4)
        self.assertEqual(self.enviar()[0], 303)


if __name__ == "__main__":
    unittest.main()

import hashlib
import io
import re
import time
import unittest
from unittest import mock

from ops_report.web import envio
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
from tests.test_config import SEGREDO_PAINEL, SENHA_PAINEL
from tests.test_web_app import CABECALHOS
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


class BaseEnvio(BasePainel):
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


if __name__ == "__main__":
    unittest.main()

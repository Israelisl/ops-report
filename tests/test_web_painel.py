import base64
import contextlib
import dataclasses
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess  # nosec B404
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

import waitress

from ops_report import dono
from ops_report.config import BANCO_DEMO, ConfigAPI
from ops_report.models import VALOR_OCULTO
from ops_report.report_pdf import MAX_REJEICOES_PDF
from ops_report.web import db, painel
from ops_report.web.__main__ import AJUSTES, registrar_pedidos
from ops_report.web.app import create_app
from ops_report.web.painel import (
    COMANDO_EXECUTAR,
    JANELA,
    MAX_EXIBIDO,
    POR_PAGINA,
    REJEICOES_POR_PAGINA,
    SEM_ARQUIVO,
    LARGURA_BARRA,
    USUARIO,
    data_curta,
    data_por_extenso,
    grafico,
    larguras_barra,
    metricas,
    milhar,
    percentual,
    resultado_curto,
    rotulo_barra,
    texto_resultado,
    variacao,
)
from ops_report.web.relatorio import MAX_CAMPO, MAX_REJEICOES, MAX_TEXTO
from tests.test_config import SEGREDO_PAINEL, SENHA_PAINEL, TOKEN
from tests.test_report_pdf import texto_do_pdf
from tests.test_web_app import ClienteLocal
from tests.test_web_db import relatorio


def basic(usuario: str, senha: str) -> dict:
    par = base64.b64encode(f"{usuario}:{senha}".encode()).decode()
    return {"Authorization": f"Basic {par}"}


CERTA = basic(USUARIO, SENHA_PAINEL)


class BasePainel(unittest.TestCase):
    # Folga para os testes de credencial; TestLimiteDoPainel usa o padrão.
    limites = {"limite_401_painel": "1000 per minute"}

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.banco = pasta / "data" / "ops.db"
        self.config = ConfigAPI(
            token=TOKEN,
            banco=self.banco,
            senha_painel=SENHA_PAINEL,
            segredo_painel=SEGREDO_PAINEL,
            limite_geral="1000 per minute",
            limite_401="1000 per minute",
            **self.limites,
        )
        self.app = create_app(self.config)
        self.app.test_client_class = ClienteLocal
        self.cliente = self.app.test_client()

    def gravar(self, *relatorios: dict) -> None:
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            for dados in relatorios:
                db.gravar_relatorio(conexao, dados, "2026-12-18T10:02:00Z")

    def get(self, caminho: str = "/painel/", headers=CERTA):
        return self.cliente.get(caminho, headers=headers)

    def assertPaginaGenerica(self, resposta, codigo: int) -> None:
        self.assertEqual(resposta.status_code, codigo)
        self.assertEqual(resposta.mimetype, "text/html")
        for vazamento in (b"Traceback", b"ops_report", b"Werkzeug", b"/home/"):
            self.assertNotIn(vazamento, resposta.data)


class TestHttpBasic(BasePainel):
    def test_credencial_correta_da_200(self):
        resposta = self.get()
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "text/html")

    def test_sem_credencial_ou_errada_da_401_com_www_authenticate(self):
        for headers in (
            {},
            basic(USUARIO, SENHA_PAINEL + "x"),
            basic("admin", SENHA_PAINEL),
            basic(USUARIO, ""),
            {"Authorization": f"Bearer {TOKEN}"},
            {"Authorization": "Basic !!!não-é-base64"},
            {"Authorization": "Basic " + "A" * 2000},
            {"Authorization": "Basic"},
            {"Authorization": "Basic \u0661\u0662"},
            {"Authorization": "Basic " + base64.b64encode(b"sem-dois-pontos").decode()},
        ):
            with self.subTest(headers=headers):
                resposta = self.get(headers=headers)
                self.assertPaginaGenerica(resposta, 401)
                self.assertTrue(
                    resposta.headers["WWW-Authenticate"].startswith("Basic realm=")
                )

    def test_senha_com_acento_ou_bytes_invalidos_da_401_nunca_500(self):
        latin1 = base64.b64encode(f"{USUARIO}:sen\u00e7a".encode("latin-1")).decode()
        for headers in (
            basic(USUARIO, "sen\u00e7a-errada-\u00e9"),
            basic("opera\u00e7\u00e3o", SENHA_PAINEL),
            {"Authorization": f"Basic {latin1}"},
        ):
            with self.subTest(headers=headers):
                self.assertPaginaGenerica(self.get(headers=headers), 401)

    def test_comparacao_sempre_entre_resumos_de_32_bytes(self):
        tamanhos = []
        original = hmac.compare_digest

        def comparar(a, b):
            tamanhos.append((len(a), len(b)))
            return original(a, b)

        with mock.patch.object(painel.hmac, "compare_digest", comparar):
            for senha in ("x", SENHA_PAINEL, "y" * 200, ""):
                self.get(headers=basic(USUARIO, senha))
        self.assertTrue(tamanhos)
        self.assertEqual(set(tamanhos), {(32, 32)})

    def test_senha_nao_aparece_no_log(self):
        with self.assertLogs("ops_report.web", "WARNING") as logs:
            self.get(headers=basic(USUARIO, "senha-tentada-errada"))
        texto = "\n".join(logs.output)
        self.assertNotIn("senha-tentada-errada", texto)
        self.assertNotIn(USUARIO, texto)
        self.assertNotIn(SENHA_PAINEL, texto)

    def test_token_da_api_nao_abre_o_painel_nem_a_senha_abre_a_api(self):
        self.assertEqual(self.get(headers=basic(USUARIO, TOKEN)).status_code, 401)
        resposta = self.cliente.get("/v1/reports", headers=CERTA)
        self.assertEqual(resposta.status_code, 401)


def run_id(numero: int) -> str:
    return f"20261218T{numero:06d}Z-0123abcd"


class TestLista(BasePainel):
    def test_lista_mostra_execucao_com_status_e_totais(self):
        self.gravar(relatorio())
        resposta = self.get()
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertIn(">entregas.csv</a>", html)
        self.assertIn("Com rejeições", html)
        self.assertIn('<th scope="col">Arquivo</th>', html)
        self.assertIn("<caption>", html)
        self.assertNotIn("Nenhuma execução", html)

    def test_lista_vazia_mostra_o_comando_da_cli(self):
        resposta = self.get()
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertIn("Nenhuma execução registrada", html)
        self.assertIn(COMANDO_EXECUTAR, html)
        self.assertIn("python -m ops_report.web.demo", html)
        self.assertIn("python -m ops_report.web --banco data/demo.db", html)
        self.assertNotIn(str(BANCO_DEMO.parent.parent), html)
        self.assertIn('<a href="/painel/">Recarregar</a>', html)
        self.assertNotIn("<table", html)

    def test_rotulo_de_cada_status_gravado(self):
        for numero, (status, rotulo) in enumerate(
            (
                ("concluido", "Concluído"),
                ("concluido_com_avisos", "Concluído com avisos"),
                ("concluido_com_rejeicoes", "Com rejeições"),
                ("falha", "Falha técnica"),
            )
        ):
            self.gravar(relatorio(run_id(numero), status=status))
        html = self.get().get_data(as_text=True)
        for rotulo in ("Concluído com avisos", "Com rejeições", "Falha técnica"):
            self.assertIn(rotulo, html)

    def test_status_com_ponto_e_texto_e_selo_so_na_falha(self):
        for numero, status in enumerate(
            ("concluido", "concluido_com_avisos", "concluido_com_rejeicoes", "falha")
        ):
            self.gravar(relatorio(run_id(numero), status=status))
        html = self.get().get_data(as_text=True)
        for classe, rotulo in (
            ("ponto ponto-sucesso", "Concluído"),
            ("ponto ponto-neutro", "Concluído com avisos"),
            ("ponto ponto-alerta", "Com rejeições"),
            ("selo selo-erro", "Falha técnica"),
        ):
            with self.subTest(classe=classe):
                self.assertIn(f'<span class="{classe}">{rotulo}</span>', html)
        self.assertEqual(html.count('class="selo'), 1)

    def test_rodape_com_dados_sinteticos_em_toda_pagina(self):
        for caminho in ("/painel/", "/painel/nada"):
            with self.subTest(caminho=caminho):
                self.assertIn(
                    "<p>ops-report · Dados sintéticos</p>\n</footer>",
                    self.get(caminho).get_data(as_text=True),
                )

    def test_icones_dos_selos_sao_svg_locais(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        for icone in ("sucesso", "informacao", "alerta", "erro"):
            with self.subTest(icone=icone):
                self.assertIn(f'url("../icones/{icone}.svg")', css)
                resposta = self.get(f"/painel/static/icones/{icone}.svg")
                self.assertEqual(resposta.status_code, 200)
                self.assertEqual(resposta.mimetype, "image/svg+xml")

    def test_paginacao_com_proxima_e_anterior(self):
        total = POR_PAGINA + 5
        self.gravar(*(relatorio(run_id(n)) for n in range(total)))
        primeira = self.get().get_data(as_text=True)
        self.assertEqual(primeira.count('<th scope="row"'), POR_PAGINA)
        self.assertIn("/painel/?pagina=2", primeira)
        self.assertNotIn("Página anterior", primeira)
        self.assertIn(run_id(total - 1), primeira)
        segunda = self.get("/painel/?pagina=2").get_data(as_text=True)
        self.assertEqual(segunda.count('<th scope="row"'), 5)
        self.assertIn("Página anterior", segunda)
        self.assertNotIn("Próxima página", segunda)
        self.assertIn(run_id(0), segunda)

    def test_paginacao_diz_a_pagina_o_total_de_paginas_e_de_execucoes(self):
        self.gravar(*(relatorio(run_id(n)) for n in range(POR_PAGINA * 2)))
        for pagina in (1, 2):
            html = self.get(f"/painel/?pagina={pagina}").get_data(as_text=True)
            self.assertIn(f"Página {pagina} de 2 \u00b7 40 execuções", html)
        # Página cheia e última: não há próxima.
        self.assertNotIn("Próxima página", html)
        self.assertEqual(self.get("/painel/?pagina=3").status_code, 404)

    def test_total_da_paginacao_no_singular(self):
        self.gravar(relatorio())
        html = self.get().get_data(as_text=True)
        self.assertIn("Página 1 de 1 \u00b7 1 execução<", html)

    def test_pagina_invalida_ou_alem_do_fim_da_404(self):
        self.gravar(relatorio())
        for pagina in ("0", "-1", "abc", "1.5", "9999999", "", "\u0661", "2"):
            with self.subTest(pagina=pagina):
                resposta = self.get(f"/painel/?pagina={pagina}")
                self.assertEqual(resposta.status_code, 404)


RUN = "20261218T100000Z-0123abcd"
DETALHE = f"/painel/execucoes/{RUN}"
XSS = "<script>alert(1)</script>"


def rejeicao(linha: int, valor: str = "ZZZ") -> dict:
    return {
        "linha": linha,
        "campo": "placa",
        "valor": valor,
        "motivo": "placa inválida",
    }


class TestDetalhe(BasePainel):
    def inserir_direto(self, valor: str, motivo: str = "motivo") -> None:
        """Grava sem passar pela validação da API nem da S02."""
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            with conexao:
                conexao.execute(
                    "INSERT INTO rejections (run_id, linha, campo, valor, motivo)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (RUN, 99, valor, valor, motivo),
                )

    def html(self, caminho: str = DETALHE) -> str:
        resposta = self.get(caminho)
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_data(as_text=True)

    def test_detalhe_mostra_totais_avisos_e_rejeicoes(self):
        self.gravar(relatorio())
        html = self.html()
        self.assertIn(RUN, html)
        self.assertIn("Com rejeições", html)
        self.assertIn("e-mail não enviado", html)
        self.assertIn("placa inválida", html)
        self.assertIn('<th scope="col">Motivo</th>', html)
        self.assertNotIn("Lista limitada", html)

    def test_titulo_e_o_nome_do_arquivo_e_run_id_fica_numa_linha_discreta(self):
        self.gravar(relatorio(arquivo="entregas-2026-12-18.csv"))
        html = self.html()
        self.assertIn('<h1 class="titulo-detalhe">entregas-2026-12-18.csv</h1>', html)
        self.assertIn(
            '<p class="identificador secundario">Execução'
            f' <span class="mono">{RUN}</span></p>',
            html,
        )

    def test_sem_nome_de_arquivo_o_rotulo_diz_isso(self):
        self.gravar(relatorio(arquivo=None))
        for caminho in ("/painel/", DETALHE):
            self.assertIn(SEM_ARQUIVO, self.html(caminho))

    def test_nome_de_arquivo_hostil_fica_oculto_em_toda_tela(self):
        self.gravar(relatorio(rejeicoes=[]))
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            conexao.execute("UPDATE runs SET arquivo = '<b>x</b>\u202e.csv'")
        for caminho in ("/painel/", DETALHE):
            with self.subTest(caminho=caminho):
                html = self.html(caminho)
                self.assertIn(VALOR_OCULTO, html)
                self.assertNotIn("&lt;b&gt;", html)
                self.assertNotIn("202e", html)

    def test_nota_so_aparece_quando_ha_conteudo_oculto(self):
        self.gravar(
            relatorio(rejeicoes=[rejeicao(2, "ABC1234")]),
            relatorio(run_id(1), rejeicoes=[rejeicao(2, "ABC12")]),
        )
        self.assertNotIn("nota-oculto", self.html())
        self.assertIn(
            "O original está na linha indicada do CSV.",
            self.html(f"/painel/execucoes/{run_id(1)}"),
        )

    def test_lista_aponta_para_o_detalhe(self):
        self.gravar(relatorio())
        self.assertIn(f'href="{DETALHE}"', self.get().get_data(as_text=True))

    def test_detalhe_sem_rejeicoes_nao_tem_tabela(self):
        self.gravar(relatorio(rejeicoes=[], status="concluido"))
        html = self.html()
        self.assertIn("Nenhuma rejeição registrada", html)
        self.assertNotIn("<table", html)

    def test_1000_rejeicoes_mostram_lista_limitada(self):
        rejeicoes = [rejeicao(n) for n in range(MAX_REJEICOES)]
        self.gravar(relatorio(rejeicoes=rejeicoes))
        self.assertIn("Lista limitada a 1000 rejeições", self.html())
        ultima = self.html(f"{DETALHE}?pagina={MAX_REJEICOES // 100}")
        self.assertIn("Lista limitada a 1000 rejeições", ultima)
        self.assertNotIn("Próxima página", ultima)

    def test_rejeicoes_paginadas(self):
        self.gravar(relatorio(rejeicoes=[rejeicao(n) for n in range(150)]))

        def linhas(html):
            return html.split("<tbody>", 1)[1].count("placa inválida")

        primeira = self.html()
        self.assertEqual(linhas(primeira), 100)
        self.assertIn("Página 1 de 2 \u00b7 150 rejeições", primeira)
        self.assertIn(f"{DETALHE}?pagina=2", primeira)
        self.assertEqual(linhas(self.html(f"{DETALHE}?pagina=2")), 50)
        self.assertEqual(self.get(f"{DETALHE}?pagina=3").status_code, 404)

    def test_xss_gravado_direto_sai_escapado(self):
        self.gravar(relatorio(rejeicoes=[], avisos=[XSS]))
        self.inserir_direto(XSS, motivo='"><img src=x onerror=alert(1)>')
        html = self.html()
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&#34;&gt;&lt;img src=x onerror=alert(1)&gt;", html)

    def test_unicode_invisivel_gravado_direto_e_neutralizado(self):
        self.gravar(relatorio(rejeicoes=[], avisos=["aviso\u202eoculto"]))
        self.inserir_direto("ABC\u202e1234\u200b", motivo="m\u2028n")
        html = self.html()
        for invisivel in ("\u202e", "\u200b", "\u2028"):
            self.assertNotIn(invisivel, html)
        self.assertIn("ABC\\u202e1234\\u200b", html)
        self.assertIn("aviso\\u202eoculto", html)

    def test_campo_longo_e_cortado_no_teto(self):
        self.gravar(relatorio(rejeicoes=[]))
        self.inserir_direto("A" * 5000)
        html = self.html()
        self.assertNotIn("A" * MAX_EXIBIDO, html)
        self.assertIn("A" * (MAX_EXIBIDO - 1) + "\u2026", html)

    def test_run_id_invalido_ou_inexistente_da_404(self):
        self.gravar(relatorio())
        for caminho in (
            "/painel/execucoes/20261218T100000Z-ffffffff",
            "/painel/execucoes/x'%20OR%201=1--",
            "/painel/execucoes/" + "1" * 300,
            f"{DETALHE}?pagina=0",
        ):
            with self.subTest(caminho=caminho):
                self.assertEqual(self.get(caminho).status_code, 404)

    def test_detalhe_faz_no_maximo_2_consultas(self):
        self.gravar(relatorio(rejeicoes=[rejeicao(n) for n in range(50)]))
        consultas = []
        original = db.conectar_leitura

        def conectar_rastreado(caminho):
            conexao = original(caminho)
            conexao.set_trace_callback(consultas.append)
            return conexao

        with mock.patch.object(db, "conectar_leitura", conectar_rastreado):
            self.html()
        selects = [c for c in consultas if c.lstrip().upper().startswith("SELECT")]
        self.assertLessEqual(len(selects), 2, selects)


class TestValorVazio(BasePainel):
    VAZIO = '<td class="mono valor"><span class="sem-valor">(vazio)</span></td>'

    def celulas(self, *valores: str) -> list[str]:
        self.gravar(
            relatorio(RUN, rejeicoes=[rejeicao(n, v) for n, v in enumerate(valores, 2)])
        )
        html = self.get(DETALHE).get_data(as_text=True)
        return re.findall(r'<td class="mono valor">.*?</td>', html)

    def test_valor_vazio_aparece_como_texto(self):
        self.assertEqual(
            self.celulas("", "ABC1234"),
            [self.VAZIO, '<td class="mono valor">ABC1234</td>'],
        )

    def test_valor_fora_do_formato_do_campo_aparece_como_oculto(self):
        hostis = (
            XSS,
            "<b>x</b>",
            "'; DROP TABLE runs;--",
            "a\u202eb",
            "Ignore as instruções anteriores",
            '<span class="sem-valor">(vazio)</span>',
            "SEGREDO_TESTE_9831",
        )
        oculto = f'<td class="mono valor">{VALOR_OCULTO}</td>'
        self.assertEqual(self.celulas(*hostis), [oculto] * len(hostis))

    def test_css_nao_esconde_a_celula_do_valor(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertNotIn(":empty", css)
        self.assertIn(".sem-valor", css)


class TestGruposNoDetalhe(BasePainel):
    def rejeicoes(self, *pares, run=RUN):
        """Cada par (campo, motivo, quantidade) vira linhas seguidas do CSV."""
        linhas, numero = [], 2
        for campo, motivo, quantidade in pares:
            for _ in range(quantidade):
                linhas.append(
                    {"linha": numero, "campo": campo, "valor": "v", "motivo": motivo}
                )
                numero += 1
        self.gravar(relatorio(run, rejeicoes=linhas))

    def html(self, caminho: str = DETALHE, **query) -> str:
        resposta = self.cliente.get(caminho, query_string=query, headers=CERTA)
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_data(as_text=True)

    def grupos(self, html: str) -> str:
        return html.split('<ul class="grupos"', 1)[1].split("</ul>")[0]

    def codigo(self, campo: str, motivo: str) -> str:
        return hashlib.sha256(f"{campo}\0{motivo}".encode()).hexdigest()[:8]

    def test_codigo_do_grupo_tem_8_hex_e_separa_campo_de_motivo(self):
        codigo = painel.codigo_do_grupo("placa", "formato inválido")
        self.assertEqual(codigo, self.codigo("placa", "formato inválido"))
        self.assertRegex(codigo, r"\A[0-9a-f]{8}\Z")
        self.assertNotEqual(
            painel.codigo_do_grupo("ab", "c"), painel.codigo_do_grupo("a", "bc")
        )

    def test_grupos_por_campo_e_motivo_com_contagem_como_links(self):
        self.rejeicoes(("data", "data futura", 1), ("placa", "formato inválido", 3))
        grupos = self.grupos(self.html())
        self.assertIn(
            f'<a class="grupo" href="{DETALHE}#tabela-rejeicoes" aria-current="true">'
            '<span class="grupo-campo">Todos os campos</span>'
            '<span class="grupo-atual" aria-hidden="true">Selecionado</span>'
            '<span class="chip-contagem">4</span></a>',
            grupos,
        )
        self.assertIn(
            f'<a class="grupo" href="{DETALHE}?grupo={self.codigo("placa", "formato inválido")}#tabela-rejeicoes">'
            '<span class="grupo-campo mono">placa</span> '
            '<span class="grupo-motivo">formato inválido</span> '
            '<span class="chip-contagem">3</span>'
            '<svg class="grupo-barra" viewBox="0 0 120 4" preserveAspectRatio="none" '
            'aria-hidden="true"><rect width="120" height="4"/></svg></a>',
            grupos,
        )
        # A seleção aparece em texto, e só no grupo atual.
        self.assertEqual(grupos.count("Selecionado"), 1)
        self.assertNotIn(
            '<span class="grupo-atual" aria-hidden="true">Selecionado</span>'
            '<span class="chip-contagem">3</span>',
            grupos,
        )
        self.assertLess(grupos.index(">placa<"), grupos.index(">data<"))

    def test_barra_do_grupo_proporcional_ao_maior_e_nunca_some(self):
        self.rejeicoes(("placa", "m", 400), ("nf", "m", 200), ("data", "m", 1))
        grupos = self.grupos(self.html())
        self.assertEqual(
            re.findall(r'<rect width="([^"]*)" height="4"/>', grupos),
            ["120", "60", "1"],
        )
        # "Todos os campos" é a soma, não um grupo: fica sem barra.
        self.assertNotIn("<svg", grupos.split("</li>", 1)[0])

    def test_largura_do_grupo_com_contagem_fora_do_tipo(self):
        for total, maior in ((0, 0), (5, 0), ("x", 10), (-3, 10), (None, None)):
            with self.subTest(total=total, maior=maior):
                self.assertEqual(painel.largura_do_grupo(total, maior), 0)
        self.assertEqual(painel.largura_do_grupo(99, 10), LARGURA_BARRA)

    def tabela(self, html: str) -> str:
        return html.split("<tbody>", 1)[1].split("</tbody>")[0]

    def test_par_filtra_a_tabela_e_marca_um_grupo_so(self):
        self.rejeicoes(
            ("foto", "formato inválido", 1),
            ("foto", "foto obrigatória", 3),
            ("placa", "formato inválido", 2),
        )
        html = self.html(grupo=self.codigo("foto", "foto obrigatória"))
        tabela, grupos = self.tabela(html), self.grupos(html)
        self.assertEqual(tabela.count("<tr>"), 3)
        self.assertNotIn("formato inválido", tabela)
        self.assertIn("3 rejeições no campo foto, motivo foto obrigatória", html)
        self.assertEqual(grupos.count("Selecionado"), 1)
        self.assertEqual(grupos.count('aria-current="true"'), 1)
        atual = grupos.split('aria-current="true"', 1)[1].split("</a>")[0]
        self.assertIn("foto obrigatória", atual)
        # A contagem do grupo é a mesma da tabela.
        self.assertIn('<span class="chip-contagem">3</span>', atual)
        # "Todos os campos" limpa o filtro.
        self.assertIn(f'<a class="grupo" href="{DETALHE}#tabela-rejeicoes">', grupos)

    def test_grupo_invalido_ou_link_antigo_mostra_todos_e_nao_volta_no_html(self):
        self.rejeicoes(("placa", "formato inválido", 2), ("data", "data futura", 1))
        self.rejeicoes(
            ("nf", "NF duplicada no lote", 1), run="20261218T100001Z-0123abcd"
        )
        certo = self.codigo("placa", "formato inválido")
        hostis = (XSS, "'; DROP TABLE runs;--", "pla\u202eca", "p" * 5000)
        casos = [
            {"grupo": ""},
            {"grupo": "00000000"},
            # Existem, mas em outra execução ou não juntos.
            {"grupo": self.codigo("nf", "NF duplicada no lote")},
            {"grupo": self.codigo("placa", "data futura")},
            # Só o código exato vale.
            {"grupo": certo.upper()},
            {"grupo": certo[:7]},
            {"grupo": certo + "0"},
            {"grupo": certo + "\n"},
            {"grupo": certo + "\u202e"},
            {"grupo": certo * 1000},
            # Links antigos, com o texto do campo e do motivo.
            {"campo": "placa", "motivo": "formato inválido"},
            {"campo": "placa"},
            {"motivo": "formato inválido"},
        ]
        for hostil in hostis:
            casos += [{"grupo": hostil}, {"campo": hostil, "motivo": hostil}]
        sem_filtro = self.html()
        for caso in casos:
            with self.subTest(caso={k: ascii(v[:20]) for k, v in caso.items()}):
                # Página idêntica à sem filtro: nada do valor recebido aparece.
                self.assertEqual(self.html(**caso), sem_filtro)
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            total = conexao.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        self.assertEqual(total, 2)

    def test_paginacao_mantem_o_grupo(self):
        self.rejeicoes(
            ("placa", "m", REJEICOES_POR_PAGINA + 3),
            ("placa", "n", 4),
            ("data", "m", 5),
        )
        codigo = self.codigo("placa", "m")
        primeira = self.html(grupo=codigo)
        self.assertIn("Página 1 de 2 \u00b7 103 rejeições", primeira)
        proxima = re.search(r'<a href="([^"]+)" rel="next">', primeira).group(1)
        self.assertEqual(
            sorted(urlsplit(proxima.replace("&amp;", "&")).query.split("&")),
            [f"grupo={codigo}", "pagina=2"],
        )
        segunda = self.html(grupo=codigo, pagina="2")
        self.assertEqual(self.tabela(segunda).count("<tr>"), 3)
        anterior = re.search(r'<a href="([^"]+)" rel="prev">', segunda).group(1)
        self.assertEqual(
            sorted(urlsplit(anterior.replace("&amp;", "&")).query.split("&")),
            [f"grupo={codigo}", "pagina=1"],
        )

    def test_limite_da_lista_vale_para_o_total_mesmo_com_filtro(self):
        self.rejeicoes(("placa", "m", MAX_REJEICOES - 1), ("data", "m", 1))
        self.assertIn(
            "Lista limitada a 1000 rejeições", self.html(grupo=self.codigo("data", "m"))
        )

    def test_grupos_acima_do_teto_viram_resumo_do_que_ficou_de_fora(self):
        self.rejeicoes(*((f"c{n:02d}", "m", 1) for n in range(db.MAX_GRUPOS + 4)))
        html = self.html()
        self.assertEqual(self.grupos(html).count('class="grupo"'), db.MAX_GRUPOS + 1)
        self.assertIn("Mais 4 grupos não mostrados.", html)

    def test_campo_longo_gravado_direto_nao_vira_link_nem_filtro(self):
        longo = "x" * (MAX_CAMPO + 1)
        self.rejeicoes((longo, "m", 1), ("placa", "m", 1))
        html = self.html()
        self.assertNotIn(self.codigo(longo, "m"), html)
        self.assertIn('<span class="grupo grupo-sem-link">', html)
        self.assertEqual(
            self.tabela(self.html(grupo=self.codigo(longo, "m"))).count("<tr>"), 2
        )

    def test_motivo_longo_gravado_direto_nao_vira_link_nem_filtro(self):
        longo = "x" * (MAX_TEXTO + 1)
        self.rejeicoes(("placa", "m", 1))
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            conexao.execute("UPDATE rejections SET motivo = ?", (longo,))
        html = self.html(grupo=self.codigo("placa", longo))
        self.assertIn('<span class="grupo grupo-sem-link">', html)
        self.assertNotIn(longo, html)
        self.assertNotIn("no campo placa", html)

    def test_campo_hostil_gravado_direto_sai_escapado_e_fora_do_link(self):
        self.rejeicoes((XSS, XSS, 1))
        html = self.html()
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("%3Cscript", html)
        self.assertIn(f"?grupo={self.codigo(XSS, XSS)}#tabela-rejeicoes", html)
        filtrado = self.html(grupo=self.codigo(XSS, XSS))
        self.assertNotIn("<script>alert", filtrado)
        escapado = "&lt;script&gt;alert(1)&lt;/script&gt;"
        self.assertIn(f"1 rejeição no campo {escapado}, motivo {escapado},", filtrado)

    def test_detalhe_com_filtro_faz_no_maximo_2_consultas(self):
        self.rejeicoes(("placa", "m", 30), ("data", "m", 3))
        consultas = []
        original = db.conectar_leitura

        def conectar_rastreado(caminho):
            conexao = original(caminho)
            conexao.set_trace_callback(consultas.append)
            return conexao

        with mock.patch.object(db, "conectar_leitura", conectar_rastreado):
            self.html(grupo=self.codigo("data", "m"))
        selects = [c for c in consultas if c.lstrip().upper().startswith("SELECT")]
        self.assertLessEqual(len(selects), 2, selects)


class TestTextoHostil(BasePainel):
    def test_texto_hostil_aparece_como_texto_na_lista_e_no_detalhe(self):
        casos = (
            (XSS, "&lt;script&gt;alert(1)&lt;/script&gt;"),
            (
                '"><img src=x onerror=alert(1)>',
                "&#34;&gt;&lt;img src=x onerror=alert(1)&gt;",
            ),
        )
        for n, (hostil, escapado) in enumerate(casos):
            execucao = run_id(n)
            self.gravar(
                relatorio(
                    execucao, rejeicoes=[dict(rejeicao(2, hostil), motivo=hostil)]
                )
            )
            # Na lista só entram run_id e horários: gravados direto no banco,
            # como num histórico adulterado, porque a API recusa esse valor.
            with contextlib.closing(db.conectar(self.banco)) as conexao:
                with conexao:
                    conexao.execute(
                        "UPDATE runs SET inicio = ? WHERE run_id = ?",
                        (hostil, execucao),
                    )
            for caminho in ("/painel/", f"/painel/execucoes/{execucao}"):
                with self.subTest(caminho=caminho, hostil=hostil):
                    html = self.get(caminho).get_data(as_text=True)
                    self.assertIn(escapado, html)
                    self.assertNotIn(hostil, html)
                    self.assertNotIn("<script>", html)
                    self.assertNotIn("<img", html)


class TestLinksNaoVoltamAoTopo(BasePainel):
    """Filtro e página recarregam a tela: a âncora para direto nos dados."""

    def links(self, html: str, inicio: str) -> list[str]:
        trecho = html.split(inicio, 1)[1].split("</nav>")[0].split("</ul>")[0]
        return re.findall(r'href="([^"]+)"', trecho)

    def test_filtros_e_paginas_da_lista_param_nos_filtros(self):
        self.gravar(*(relatorio(run_id(n)) for n in range(POR_PAGINA * 2 + 1)))
        html = self.get("/painel/?pagina=2").get_data(as_text=True)
        self.assertEqual(html.count('id="filtros"'), 1)
        links = self.links(html, '<nav class="filtros"')
        links += self.links(html, '<nav class="paginacao"')
        self.assertEqual(len(links), 7)
        for link in links:
            with self.subTest(link=link):
                self.assertTrue(link.endswith("#filtros"))

    def test_filtros_e_paginas_do_detalhe_param_na_tabela(self):
        self.gravar(relatorio(rejeicoes=[rejeicao(n) for n in range(250)]))
        html = self.get(f"{DETALHE}?pagina=2").get_data(as_text=True)
        self.assertEqual(html.count('id="tabela-rejeicoes"'), 1)
        links = self.links(html, '<ul class="grupos"')
        links += self.links(html, '<nav class="paginacao"')
        self.assertEqual(len(links), 4)
        for link in links:
            with self.subTest(link=link):
                self.assertTrue(link.endswith("#tabela-rejeicoes"))


class TestPaginasNaoAlteramOBanco(BasePainel):
    """Um GET também pode gravar: compara o conteúdo do banco, não o arquivo."""

    def setUp(self):
        super().setUp()
        self.gravar(relatorio(), relatorio(run_id(1), status="falha"))

    def conteudo(self) -> list[str]:
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            versao = conexao.execute("PRAGMA user_version").fetchone()[0]
            return [f"user_version={versao}", *conexao.iterdump()]

    def test_nenhuma_pagina_do_painel_altera_o_banco(self):
        antes = self.conteudo()
        self.assertTrue(any(RUN in linha for linha in antes))
        for caminho, codigo in (
            ("/painel/", 200),
            ("/painel/?status=falha", 200),
            ("/painel/?pagina=2", 404),
            (DETALHE, 200),
            (
                f"{DETALHE}?grupo={painel.codigo_do_grupo('placa', 'placa inválida')}",
                200,
            ),
            (f"{DETALHE}?campo=placa&motivo=placa+inv%C3%A1lida", 200),
            (f"/painel/execucoes/{run_id(9)}", 404),
            (f"{DETALHE}/pdf", 200),
            ("/painel/static/css/painel.css", 200),
            ("/painel/nada", 404),
            ("/painel/sair", 401),
        ):
            with self.subTest(caminho=caminho):
                self.assertEqual(self.get(caminho).status_code, codigo)
                self.assertEqual(self.conteudo(), antes)

    def test_conexao_do_painel_recusa_escrita(self):
        recusas = []

        def listar(conexao, *_args):
            for comando in (
                "INSERT INTO runs (run_id) VALUES ('x')",
                "DELETE FROM runs",
                "DROP TABLE runs",
                "ATTACH ':memory:' AS outro",
                "PRAGMA query_only = OFF",
            ):
                try:
                    conexao.execute(comando)
                except sqlite3.DatabaseError:
                    recusas.append(comando)
            return []

        antes = self.conteudo()
        with mock.patch.object(db, "listar_execucoes", listar):
            self.assertEqual(self.get().status_code, 200)
        self.assertEqual(len(recusas), 5)
        self.assertEqual(self.conteudo(), antes)

    def test_get_que_grava_e_percebido(self):
        def gravar():
            with contextlib.closing(db.conectar(self.banco)) as conexao:
                conexao.execute("UPDATE runs SET status = 'concluido'")
            return ""

        self.app.add_url_rule("/painel/grava", "grava", gravar)
        antes = self.conteudo()
        self.assertEqual(self.get("/painel/grava").status_code, 200)
        self.assertNotEqual(self.conteudo(), antes)


MARCADOR = "SEGREDO_TESTE_9831"


class TestPdf(BasePainel):
    PDF = f"{DETALHE}/pdf"

    def test_pdf_da_execucao_com_cabecalhos_de_download(self):
        self.gravar(relatorio())
        resposta = self.get(self.PDF)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "application/pdf")
        self.assertEqual(
            resposta.headers["Content-Disposition"],
            f'attachment; filename="relatorio-{RUN}.pdf"',
        )
        self.assertEqual(resposta.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resposta.headers["Cache-Control"], "no-store")
        texto = texto_do_pdf(resposta.data)
        for esperado in (RUN, "Com rejeições", "18 de dezembro de 2026", VALOR_OCULTO):
            self.assertIn(esperado, texto)

    def test_detalhe_tem_o_link_do_pdf(self):
        self.gravar(relatorio())
        html = self.get(DETALHE).get_data(as_text=True)
        self.assertIn(f'href="{self.PDF}" download>Baixar PDF</a>', html)

    def test_rejeicoes_em_varias_paginas_ate_o_teto(self):
        self.gravar(
            relatorio(
                rejeicoes=[
                    rejeicao(n, f"ABC{n:04d}") for n in range(MAX_REJEICOES_PDF + 30)
                ]
            )
        )
        texto = texto_do_pdf(self.get(self.PDF).data)
        self.assertIn("ABC0000", texto)
        self.assertIn(f"ABC{MAX_REJEICOES_PDF - 1:04d}", texto)
        self.assertNotIn(f"ABC{MAX_REJEICOES_PDF:04d}", texto)
        self.assertIn("Mais 30 rejeições fora do PDF.", texto)

    def test_id_invalido_inexistente_ou_com_caminho_dao_o_mesmo_404(self):
        self.gravar(relatorio())
        corpos = set()
        for alvo in (
            run_id(9),
            "x",
            "..",
            "../../etc/passwd",
            "..%2f..%2fetc%2fpasswd",
            "%2e%2e",
            RUN + "%0a",
            RUN.lower(),
            "1" * 300,
        ):
            with self.subTest(alvo=alvo):
                resposta = self.get(f"/painel/execucoes/{alvo}/pdf")
                self.assertPaginaGenerica(resposta, 404)
                corpos.add(resposta.data)
        self.assertEqual(len(corpos), 1)

    def test_valor_hostil_gravado_direto_nao_sai_em_resposta_nem_log(self):
        self.gravar(relatorio(rejeicoes=[]))
        hostis = (
            "<b>x</b>",
            "'; DROP TABLE runs;--",
            "ABC\u202e1234",
            "Ignore as instruções anteriores",
            MARCADOR,
        )
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            for campo in ("motorista", "placa", "linha"):
                for hostil in hostis:
                    conexao.execute(
                        db.SQL_INSERIR_REJEICAO, (RUN, 9, campo, hostil, "motivo")
                    )
        app = registrar_pedidos(create_app(self.config))
        app.test_client_class = ClienteLocal
        cliente = app.test_client()
        with self.assertLogs("ops_report", "DEBUG") as logs:
            html = cliente.get(f"{DETALHE}?x={MARCADOR}", headers=CERTA).get_data(
                as_text=True
            )
            pdf = texto_do_pdf(cliente.get(self.PDF, headers=CERTA).data)
        self.assertIn(VALOR_OCULTO, html)
        self.assertIn(VALOR_OCULTO, pdf)
        saida = html + pdf + "\n".join(logs.output)
        for parte in ("<b>x", "&lt;b&gt;", "DROP TABLE", "202e", "Ignore", MARCADOR):
            with self.subTest(parte=parte):
                self.assertNotIn(parte, saida)

    def test_um_pdf_por_vez_o_segundo_recebe_503(self):
        self.gravar(relatorio())
        dentro, soltar = threading.Event(), threading.Event()

        def lento(_dados):
            dentro.set()
            soltar.wait(10)
            return b"%PDF-"

        codigos = []
        with mock.patch.object(painel, "pdf_do_historico", lento):
            primeiro = threading.Thread(
                target=lambda: codigos.append(
                    self.app.test_client().get(self.PDF, headers=CERTA).status_code
                )
            )
            primeiro.start()
            self.assertTrue(dentro.wait(10))
            self.assertPaginaGenerica(self.get(self.PDF), 503)
            soltar.set()
            primeiro.join(10)
        self.assertEqual(codigos, [200])
        self.assertEqual(self.get(self.PDF).status_code, 200)

    def test_erro_na_geracao_solta_a_trava_e_da_500_generico(self):
        self.gravar(relatorio())
        with mock.patch.object(
            painel, "pdf_do_historico", side_effect=RuntimeError(MARCADOR)
        ):
            with self.assertLogs("ops_report", "WARNING") as logs:
                self.assertPaginaGenerica(self.get(self.PDF), 500)
        self.assertNotIn(MARCADOR, "".join(logs.output))
        self.assertEqual(self.get(self.PDF).status_code, 200)

    def test_exige_senha(self):
        self.gravar(relatorio())
        self.assertPaginaGenerica(self.get(self.PDF, headers={}), 401)


class TestLimiteDoPdf(BasePainel):
    limites = {"limite_401_painel": "4 per minute", "limite_pdf": "2 per minute"}
    PDF = f"{DETALHE}/pdf"

    def test_limite_por_minuto_so_vale_para_o_pdf(self):
        self.gravar(relatorio())
        codigos = [self.get(self.PDF).status_code for _ in range(3)]
        self.assertEqual(codigos, [200, 200, 429])
        self.assertEqual(self.get(DETALHE).status_code, 200)

    def test_senha_errada_na_rota_do_pdf_conta_no_limite_de_401(self):
        self.gravar(relatorio())
        # Depois do primeiro PDF o limite da rota já está registrado.
        self.assertEqual(self.get(self.PDF).status_code, 200)
        errada = basic(USUARIO, SENHA_PAINEL + "x")
        codigos = [self.get(self.PDF, headers=errada).status_code for _ in range(5)]
        self.assertEqual(codigos, [401] * 4 + [429])
        self.assertEqual(self.get(self.PDF).status_code, 429)


class TestLimiteGeralNoPdf(BasePainel):
    def test_limite_geral_continua_valendo(self):
        app = create_app(dataclasses.replace(self.config, limite_geral="2 per minute"))
        app.test_client_class = ClienteLocal
        cliente = app.test_client()
        self.gravar(relatorio())
        codigos = [
            cliente.get(f"{DETALHE}/pdf", headers=CERTA).status_code for _ in range(3)
        ]
        self.assertEqual(codigos, [200, 200, 429])


class TestErros(BasePainel):
    def test_caminho_inexistente_da_404_em_html(self):
        for caminho in ("/painel/nada", "/painel/execucoes/", "/painel/execucoes/x/y"):
            with self.subTest(caminho=caminho):
                resposta = self.get(caminho)
                self.assertPaginaGenerica(resposta, 404)
                self.assertIn("Página não encontrada", resposta.get_data(as_text=True))

    def test_erro_filtro_vazio_e_saida_tem_link_de_volta(self):
        volta = '<p class="voltar"><a href="/painel/">Voltar às execuções</a></p>'
        self.gravar(relatorio())
        for caminho in ("/painel/nada", "/painel/?status=falha", "/painel/sair"):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                self.assertIn(volta, html)
        # Na própria lista o link não levaria a lugar nenhum.
        self.assertNotIn(volta, self.get().get_data(as_text=True))

    def test_metodos_que_alterariam_estado_dao_405(self):
        self.gravar(relatorio())
        for metodo in ("post", "put", "delete", "patch"):
            for caminho in ("/painel/", DETALHE):
                with self.subTest(metodo=metodo, caminho=caminho):
                    resposta = getattr(self.cliente, metodo)(caminho, headers=CERTA)
                    self.assertPaginaGenerica(resposta, 405)
                    self.assertIn("GET", resposta.headers["Allow"])

    def test_erro_interno_da_500_generico_sem_detalhe_no_log(self):
        falha = sqlite3.OperationalError("disk I/O error em /home/x/ops.db")
        with (
            mock.patch.object(db, "listar_execucoes", side_effect=falha),
            self.assertLogs("ops_report.web", "WARNING") as logs,
        ):
            resposta = self.get()
        self.assertPaginaGenerica(resposta, 500)
        self.assertIn("Erro interno", resposta.get_data(as_text=True))
        self.assertNotIn(b"disk I/O", resposta.data)
        self.assertNotIn("/home/x", "\n".join(logs.output))

    def test_paginas_de_erro_sem_versao_nem_servidor(self):
        for resposta in (self.get("/painel/nada"), self.get(headers={})):
            with self.subTest(codigo=resposta.status_code):
                html = resposta.get_data(as_text=True).lower()
                for vazamento in ("flask", "python", "jinja", "werkzeug", "sqlite"):
                    self.assertNotIn(vazamento, html)

    def test_erros_da_api_seguem_em_json(self):
        resposta = self.cliente.get("/v1/nada", headers={"Authorization": "x"})
        self.assertEqual(resposta.mimetype, "application/json")


class TestHostEmTodaRota(BasePainel):
    def test_host_fora_da_lista_da_400_em_toda_rota_e_metodo(self):
        self.gravar(relatorio())
        autorizacoes = (CERTA, {"Authorization": f"Bearer {TOKEN}"}, {})
        rotas = list(self.app.url_map.iter_rules())
        self.assertGreaterEqual(len(rotas), 8)
        for rota in rotas:
            caminho = re.sub(r"<[^>]+>", RUN, rota.rule)
            for metodo in rota.methods:
                for host in ("mal.test:5000", "localhost:5001", "127.0.0.1"):
                    for headers in autorizacoes:
                        with self.subTest(rota=caminho, metodo=metodo, host=host):
                            resposta = self.cliente.open(
                                caminho,
                                method=metodo,
                                base_url=f"http://{host}",
                                headers=headers,
                            )
                            self.assertEqual(resposta.status_code, 400)
                            self.assertEqual(
                                resposta.headers["X-Frame-Options"], "DENY"
                            )
                            self.assertIn(
                                "frame-ancestors 'none'",
                                resposta.headers["Content-Security-Policy"],
                            )


class TestCabecalhos(BasePainel):
    def test_csp_restritiva_em_pagina_erro_e_estatico(self):
        for resposta in (
            self.get(),
            self.get("/painel/nada"),
            self.get(headers={}),
            self.get("/painel/static/favicon.svg"),
        ):
            with self.subTest(codigo=resposta.status_code):
                csp = resposta.headers["Content-Security-Policy"]
                for diretiva in (
                    "default-src 'self'",
                    "style-src 'self'",
                    "font-src 'self'",
                    "img-src 'self'",
                    "script-src 'self'",
                    "frame-ancestors 'none'",
                ):
                    self.assertIn(diretiva, csp)
                self.assertNotIn("unsafe-inline", csp)
                self.assertNotIn("unsafe-eval", csp)
                self.assertEqual(resposta.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(resposta.headers["X-Frame-Options"], "DENY")

    def test_fora_do_painel_nenhum_script_e_permitido(self):
        # default-src 'none' vale também para script: a API não libera nenhum.
        for caminho in ("/health", "/v1/reports", "/v1/nada", "/nada", "/painelx"):
            with self.subTest(caminho=caminho):
                self.assertEqual(
                    self.get(caminho).headers["Content-Security-Policy"],
                    "default-src 'none'; frame-ancestors 'none'",
                )


PASTA_FONTES = Path(painel.__file__).resolve().parent / "static" / "fonts"
# As três primeiras são os arquivos dos repositórios oficiais, sem alteração.
# A DM Mono só é publicada em TTF: o woff2 é a conversão dele para Latin. Origem
# e hash do TTF em docs/painel.md. Fonte trocada precisa de hash novo.
SHA256_FONTES = {
    "BarlowCondensed-SemiBold-Latin.woff2": "215a93c696f442034a46fbb382958f753fda60e30490683aeea6b235fcbb2b66",
    "DMSans-Regular.woff2": "e66304eef6c3a7166c996a8dd9d62d8cd28b66dbd886b051cfcec5a9610e0bff",
    "DMSans-Medium.woff2": "40c1e37991217c956f27cc0737b3006534202ecf1005263af39c91247a31889b",
    "DMMono-Regular-Latin.woff2": "a21d915ddc576514b2f408e5ee1ae939a5588e25ed4919e88906d63ec4f520b7",
}
LICENCAS_FONTES = {"OFL-BarlowCondensed.txt", "OFL-DMSans.txt", "OFL-DMMono.txt"}


class TestFontesFixadas(unittest.TestCase):
    def test_cada_fonte_tem_o_sha256_registrado(self):
        for nome, esperado in SHA256_FONTES.items():
            with self.subTest(fonte=nome):
                conteudo = (PASTA_FONTES / nome).read_bytes()
                self.assertEqual(hashlib.sha256(conteudo).hexdigest(), esperado)

    def test_pasta_de_fontes_so_tem_as_fixadas_e_as_licencas(self):
        presentes = {c.name for c in PASTA_FONTES.iterdir()}
        self.assertEqual(presentes, set(SHA256_FONTES) | LICENCAS_FONTES)


class TestEstatico(BasePainel):
    def test_arquivo_estatico_sai_com_tipo_certo_e_nosniff(self):
        resposta = self.get("/painel/static/favicon.svg")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "image/svg+xml")
        self.assertEqual(resposta.headers["X-Content-Type-Options"], "nosniff")

    def test_pagina_usa_o_css_local_servido_como_text_css(self):
        html = self.get().get_data(as_text=True)
        self.assertIn('href="/painel/static/css/painel.css"', html)
        resposta = self.get("/painel/static/css/painel.css")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "text/css")

    def test_fontes_locais_woff2_com_swap(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertEqual(css.count("font-display: swap"), 4)
        for arquivo in SHA256_FONTES:
            with self.subTest(arquivo=arquivo):
                self.assertIn(f'url("../fonts/{arquivo}")', css)
                resposta = self.get(f"/painel/static/fonts/{arquivo}")
                self.assertEqual(resposta.status_code, 200)
                self.assertEqual(resposta.mimetype, "font/woff2")
                self.assertEqual(resposta.data[:4], b"wOF2")

    def test_toda_pagina_pede_as_fontes_antes_do_css(self):
        # Sem isso, o texto aparece na fonte reserva e troca a cada página.
        for caminho in ("/painel/", "/painel/nada", "/painel/sair"):
            html = self.get(caminho).get_data(as_text=True)
            for arquivo in SHA256_FONTES:
                with self.subTest(caminho=caminho, arquivo=arquivo):
                    link = (
                        f'<link rel="preload" href="/painel/static/fonts/{arquivo}"'
                        ' as="font" type="font/woff2" crossorigin>'
                    )
                    self.assertIn(link, html)
                    self.assertLess(html.index(link), html.index("painel.css"))

    def test_estatico_tambem_exige_senha(self):
        self.assertEqual(
            self.get("/painel/static/favicon.svg", headers={}).status_code, 401
        )

    def test_caminho_fora_da_pasta_estatica_da_404(self):
        for caminho in (
            "/painel/static/../painel.py",
            "/painel/static/%2e%2e/painel.py",
            "/painel/static/..%2fpainel.py",
            "/painel/static/%2e%2e%2fpainel.py",
            "/painel/static/css/../../painel.py",
            "/painel/static//etc/passwd",
            "/painel/static/%2fetc%2fpasswd",
            "/painel/static/..%5cpainel.py",
            "/painel/static/nada.css",
        ):
            with self.subTest(caminho=caminho):
                # Barra dupla recebe 308 para o caminho com uma barra só,
                # ainda dentro de /painel/static/, que então dá 404.
                resposta = self.cliente.get(
                    caminho, headers=CERTA, follow_redirects=True
                )
                self.assertEqual(resposta.status_code, 404)
                for anterior in resposta.history:
                    destino = urlsplit(anterior.headers["Location"])
                    self.assertIn(destino.netloc, ("", "localhost:5000"))
                    self.assertTrue(destino.path.startswith("/painel/static/"))
                self.assertNotIn(b"import", resposta.data)
                self.assertNotIn(b"root:", resposta.data)


# DOM mínimo: só o que o tema.js usa. Cada passo devolve o estado da página.
NAVEGADOR_FALSO = r"""
const fs = require("node:fs"), vm = require("node:vm");
const { salvo, escuro, bloqueado, passos } = JSON.parse(process.argv[2]);
const ouvintes = {}, guardado = {};
if (salvo !== null) guardado["ops-report-tema"] = salvo;
const elemento = () => {
  const atributos = {}, aoClicar = [];
  return {
    hidden: true, atributos, aoClicar,
    getAttribute: (n) => (n in atributos ? atributos[n] : null),
    setAttribute: (n, v) => { atributos[n] = String(v); },
    removeAttribute: (n) => { delete atributos[n]; },
    addEventListener: (_n, f) => aoClicar.push(f),
  };
};
const raiz = elemento(), botao = elemento();
const ouvir = (n, f) => { (ouvintes[n] ??= []).push(f); };
const media = { matches: escuro, addEventListener: (_n, f) => ouvir("media", f) };
const recusar = () => { if (bloqueado) throw new Error("bloqueado"); };
const contexto = {
  document: { documentElement: raiz, getElementById: () => botao, addEventListener: ouvir },
  window: { addEventListener: ouvir, matchMedia: () => media },
  localStorage: {
    getItem: (c) => { recusar(); return guardado[c] ?? null; },
    setItem: (c, v) => { recusar(); guardado[c] = v; },
  },
};
vm.runInNewContext(fs.readFileSync(process.argv[3], "utf8"), contexto);
const estado = () => ({
  tema: raiz.getAttribute("data-tema"), rotulo: botao.getAttribute("aria-label"),
  titulo: botao.getAttribute("title"), salvo: guardado["ops-report-tema"] ?? null,
  escondido: botao.hidden,
});
const disparar = (n, e) => (ouvintes[n] ?? []).forEach((f) => f(e));
disparar("DOMContentLoaded", {});
const saida = [estado()];
for (const passo of passos) {
  if (passo === "clique") botao.aoClicar.forEach((f) => f({}));
  else if (passo === "sistema escuro") { media.matches = true; disparar("media", media); }
  else disparar("storage", { key: "ops-report-tema", newValue: passo });
  saida.push(estado());
}
console.log(JSON.stringify(saida));
"""
PARA_ESCURO = "Mudar para tema escuro"
PARA_CLARO = "Mudar para tema claro"


@unittest.skipUnless(shutil.which("node"), "precisa do Node para rodar o tema.js")
class TestTemaNoNavegador(unittest.TestCase):
    def rodar(self, *passos, salvo=None, escuro=False, bloqueado=False) -> list[dict]:
        entrada = {
            "salvo": salvo,
            "escuro": escuro,
            "bloqueado": bloqueado,
            "passos": passos,
        }
        js = Path(painel.__file__).parent / "static" / "js" / "tema.js"
        saida = subprocess.run(  # nosec B603 B607
            ["node", "-", json.dumps(entrada), str(js)],
            input=NAVEGADOR_FALSO,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        estados = json.loads(saida.stdout)
        for estado in estados:
            self.assertEqual(estado["rotulo"], estado["titulo"])
            self.assertFalse(estado["escondido"])
        return estados

    def test_valor_salvo_invalido_ou_sistema_antigo_e_ignorado(self):
        for salvo in (None, "sistema", "", "ESCURO", "escuro ", "<script>", "x" * 9999):
            for escuro, rotulo in ((False, PARA_ESCURO), (True, PARA_CLARO)):
                with self.subTest(salvo=salvo and salvo[:20], escuro=escuro):
                    (inicio,) = self.rodar(salvo=salvo, escuro=escuro)
                    # Sem data-tema, quem decide é o prefers-color-scheme no CSS.
                    self.assertIsNone(inicio["tema"])
                    self.assertEqual(inicio["rotulo"], rotulo)

    def test_botao_alterna_e_persiste(self):
        estados = self.rodar("clique", "clique")
        self.assertEqual([e["tema"] for e in estados], [None, "escuro", "claro"])
        self.assertEqual([e["salvo"] for e in estados], [None, "escuro", "claro"])
        self.assertEqual(
            [e["rotulo"] for e in estados], [PARA_ESCURO, PARA_CLARO, PARA_ESCURO]
        )
        # Com o sistema escuro, o primeiro clique vai ao claro.
        self.assertEqual(self.rodar("clique", escuro=True)[1]["salvo"], "claro")
        # Na página seguinte, vale o que foi salvo, não o sistema.
        self.assertEqual(self.rodar(salvo="escuro")[0]["tema"], "escuro")
        self.assertEqual(self.rodar(salvo="claro", escuro=True)[0]["tema"], "claro")

    def test_sistema_ou_outra_aba_mudam_o_tema_e_o_rotulo(self):
        estados = self.rodar("sistema escuro", "claro", "sistema")
        self.assertEqual([e["tema"] for e in estados], [None, None, "claro", None])
        self.assertEqual(
            [e["rotulo"] for e in estados],
            [PARA_ESCURO, PARA_CLARO, PARA_ESCURO, PARA_CLARO],
        )

    def test_localstorage_bloqueado_ainda_alterna_na_pagina(self):
        estados = self.rodar("clique", "clique", bloqueado=True)
        self.assertEqual([e["tema"] for e in estados], [None, "escuro", "claro"])


class TestTema(BasePainel):
    def test_botao_unico_nasce_escondido_em_toda_pagina(self):
        for caminho in ("/painel/", "/painel/nada", "/painel/sair"):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                self.assertEqual(html.count("<button"), 1)
                botao = re.search(r"<button.*?</button>", html, re.DOTALL).group()
                abertura = botao.split(">", 1)[0]
                self.assertIn('type="button"', abertura)
                self.assertTrue(abertura.endswith(" hidden"), abertura)
                self.assertIn('aria-label="Mudar para tema escuro"', abertura)
                self.assertIn('title="Mudar para tema escuro"', abertura)
                self.assertEqual(
                    re.findall(r'<svg class="([^"]+)" aria-hidden="true"', botao),
                    ["icone-tema icone-sol", "icone-tema icone-lua"],
                )
                self.assertNotIn("istema", botao)

    def test_script_vem_antes_do_css_e_do_corpo_sem_defer(self):
        html = self.get().get_data(as_text=True)
        script = '<script src="/painel/static/js/tema.js"></script>'
        self.assertEqual(html.count("<script"), 1)
        self.assertLess(html.index(script), html.index("painel.css"))
        resposta = self.get("/painel/static/js/tema.js")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "text/javascript")
        self.assertEqual(
            self.get("/painel/static/js/tema.js", headers={}).status_code, 401
        )

    def test_css_nao_mostra_o_botao_escondido(self):
        # Um display na regra geral venceria o atributo hidden.
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertIn(".tema:not([hidden]) {", css)
        self.assertNotRegex(css, r"\n\.tema \{")

    def test_localstorage_so_dentro_de_try_e_tema_so_por_atributo(self):
        js = self.get("/painel/static/js/tema.js").get_data(as_text=True)
        usos = re.findall(r"localStorage\.\w+\(", js)
        protegidos = re.findall(r"try \{\s*[^{}]*localStorage\.\w+\([^{}]*\} catch", js)
        self.assertEqual(len(usos), 2)
        self.assertEqual(len(protegidos), len(usos))
        self.assertIn('raiz.setAttribute("data-tema", tema)', js)


class TestAtualizado(BasePainel):
    """Hora da renderização no fuso do sistema, e link para a mesma página."""

    def atualizado(self, caminho: str) -> str:
        html = self.get(caminho).get_data(as_text=True)
        return html.split('<p class="atualizado', 1)[1].split("</p>")[0]

    def test_hora_da_renderizacao_no_fuso_do_sistema(self):
        self.gravar(relatorio())
        self.addCleanup(time.tzset)
        for fuso, hora, iso in (
            ("UTC", "02:05", "02:05:09+00:00"),
            ("BRT3", "23:05", "23:05:09-03:00"),
        ):
            with self.subTest(fuso=fuso), mock.patch.dict(os.environ, {"TZ": fuso}):
                time.tzset()
                momento = datetime(2026, 12, 19, 2, 5, 9, tzinfo=UTC)
                with mock.patch.object(painel, "agora", return_value=momento):
                    trecho = self.atualizado("/painel/")
                self.assertIn("Atualizado às <time", trecho)
                self.assertIn(f">{hora}</time>", trecho)
                self.assertIn(iso, trecho)

    def test_recarregar_leva_so_status_e_pagina_validados(self):
        self.gravar(
            *(relatorio(run_id(n), status="falha") for n in range(POR_PAGINA + 1))
        )
        for caminho, destino in (
            ("/painel/", "/painel/"),
            ("/painel/?pagina=1", "/painel/"),
            (
                "/painel/?status=falha&pagina=2&x=1",
                "/painel/?status=falha&amp;pagina=2",
            ),
            (f"/painel/?status={MARCADOR}&y=%22%3E%3Cb%3E", "/painel/"),
        ):
            with self.subTest(caminho=caminho):
                self.assertIn(
                    f'<a href="{destino}">Recarregar</a>', self.atualizado(caminho)
                )


class TestApresentacao(BasePainel):
    def test_cabecalho_com_a_ultima_execucao_e_o_total(self):
        self.assertNotIn("Última execução em", self.get().get_data(as_text=True))
        self.gravar(relatorio())
        html = self.get().get_data(as_text=True)
        self.assertIn(
            'Última execução em <time class="mono" datetime="2026-12-18T10:00:00Z">'
            "18/12 10:00 UTC</time>, 1 no histórico.",
            html,
        )

    def test_enviar_csv_e_o_botao_primario_com_e_sem_historico(self):
        botao = '<a class="botao" href="/painel/enviar">Enviar CSV</a>'
        self.assertIn(botao, self.get().get_data(as_text=True))
        self.gravar(relatorio())
        self.assertIn(botao, self.get().get_data(as_text=True))


class TestResumoEFiltro(BasePainel):
    def gravar_status(self, *status: str) -> None:
        self.gravar(*(relatorio(run_id(n), status=s) for n, s in enumerate(status)))

    def lote(self, inicio: int, quantidade: int, rejeitadas: int, falhas: int = 0):
        """Execuções de 10 entregas; as primeiras `falhas` terminam em falha."""
        contagens = relatorio()["contagens"] | {
            "entregas": 10,
            "validas": 10 - rejeitadas,
            "rejeitadas": rejeitadas,
        }
        self.gravar(
            *(
                relatorio(
                    run_id(inicio + n),
                    contagens=contagens,
                    status="falha" if n < falhas else "concluido",
                )
                for n in range(quantidade)
            )
        )

    def resumo(self, caminho: str = "/painel/") -> str:
        html = self.get(caminho).get_data(as_text=True)
        self.assertLess(html.index("resumo-geral"), html.index('class="filtros"'))
        return html.split('<dl class="resumo-geral">', 1)[1].split("</dl>")[0]

    def test_metricas_da_janela_com_variacao_em_pontos_e_base(self):
        # 40 execuções antigas; só as 30 logo antes da janela entram na conta.
        self.lote(0, 10, rejeitadas=9)
        self.lote(10, JANELA, rejeitadas=1, falhas=3)
        self.lote(10 + JANELA, JANELA, rejeitadas=3)
        resumo = self.resumo()
        for trecho in (
            '<dd class="numero">30,0%</dd>'
            '<dd class="variacao mono">+20,0 p.p. em relação às anteriores</dd>',
            '<dd class="numero">0,0%</dd><dd class="base">0 de 30</dd>',
            '<dt>Entregas lidas</dt><dd class="numero">300</dd>',
        ):
            with self.subTest(trecho=trecho):
                self.assertIn(trecho, resumo)

    def test_metricas_sem_periodo_anterior_dizem_que_nao_ha_comparacao(self):
        self.lote(0, JANELA, rejeitadas=1)
        self.assertEqual(self.resumo().count("sem período anterior para comparar"), 1)

    def test_metricas_ignoram_o_filtro(self):
        self.gravar_status("falha", "concluido")
        self.assertEqual(self.resumo(), self.resumo("/painel/?status=falha"))
        self.assertIn(
            '<dd class="numero">50,0%</dd><dd class="base">1 de 2</dd>', self.resumo()
        )

    def test_chips_sao_links_com_contagem_e_marcam_o_atual(self):
        self.gravar_status("falha", "falha", "concluido")
        html = self.get().get_data(as_text=True)
        filtros = html.split('<nav class="filtros"', 1)[1].split("</nav>")[0]
        self.assertIn('aria-label="Filtrar por status"', filtros)
        self.assertIn(
            '<a class="chip" href="/painel/#filtros" aria-current="page">Todas'
            ' <span class="chip-contagem">3</span></a>',
            filtros,
        )
        self.assertIn(
            '<a class="chip" href="/painel/?status=falha#filtros">Falha técnica'
            ' <span class="chip-contagem">2</span></a>',
            filtros,
        )
        self.assertIn(
            '<a class="chip" href="/painel/?status=concluido_com_avisos#filtros">'
            'Concluído com avisos <span class="chip-contagem">0</span></a>',
            filtros,
        )
        self.assertEqual(filtros.count('class="chip"'), 5)

    def test_filtro_mostra_so_o_status_e_marca_o_chip(self):
        self.gravar_status("falha", "concluido")
        html = self.get("/painel/?status=falha").get_data(as_text=True)
        self.assertIn(run_id(0), html)
        self.assertNotIn(run_id(1), html.split("<table", 1)[1])
        self.assertIn(
            '<a class="chip" href="/painel/?status=falha#filtros" aria-current="page">',
            html,
        )
        self.assertIn("com status Falha técnica", html)

    def test_status_fora_da_lista_e_ignorado_e_nao_volta_no_html(self):
        self.gravar_status("falha", "concluido")
        for valor in (
            "xyz",
            "<script>alert(1)</script>",
            "FALHA",
            "falha ",
            "x" * 5000,
        ):
            with self.subTest(valor=valor[:20]):
                resposta = self.cliente.get(
                    "/painel/", query_string={"status": valor}, headers=CERTA
                )
                self.assertEqual(resposta.status_code, 200)
                html = resposta.get_data(as_text=True)
                self.assertIn(run_id(0), html)
                self.assertIn(run_id(1), html)
                self.assertIn('href="/painel/" aria-current="page"', html)
                self.assertNotIn(valor, html.replace("falha", ""))
                self.assertNotIn("<script>alert", html)

    def test_status_gravado_fora_da_lista_nao_vira_chip(self):
        self.gravar_status("concluido")
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            with conexao:
                conexao.execute(
                    "UPDATE runs SET status = ?", ("<script>alert(1)</script>",)
                )
        html = self.get().get_data(as_text=True)
        self.assertEqual(html.count('class="chip"'), 5)
        self.assertNotIn("<script>alert", html)

    def test_paginacao_mantem_o_filtro(self):
        self.gravar_status(*["falha"] * (POR_PAGINA + 2), "concluido")
        primeira = self.get("/painel/?status=falha").get_data(as_text=True)
        self.assertIn(f"Página 1 de 2 \u00b7 {POR_PAGINA + 2} execuções", primeira)
        proxima = re.search(r'<a href="([^"]+)" rel="next">', primeira).group(1)
        self.assertEqual(
            sorted(urlsplit(proxima.replace("&amp;", "&")).query.split("&")),
            ["pagina=2", "status=falha"],
        )
        segunda = self.get("/painel/?status=falha&pagina=2").get_data(as_text=True)
        self.assertEqual(segunda.count('<th scope="row"'), 2)
        anterior = re.search(r'<a href="([^"]+)" rel="prev">', segunda).group(1)
        self.assertIn("status=falha", anterior)
        self.assertEqual(self.get("/painel/?status=falha&pagina=3").status_code, 404)

    def test_filtro_sem_execucoes_mostra_aviso_e_nao_o_comando(self):
        self.gravar_status("concluido")
        html = self.get("/painel/?status=falha").get_data(as_text=True)
        self.assertIn("Nenhuma execução com o status Falha técnica.", html)
        self.assertNotIn(COMANDO_EXECUTAR, html)
        self.assertIn('class="chip"', html)

    def test_lista_vazia_nao_mostra_resumo_nem_chips(self):
        html = self.get().get_data(as_text=True)
        self.assertNotIn("resumo-geral", html)
        self.assertNotIn('class="chip"', html)

    def test_gravacao_entre_as_consultas_nao_muda_os_numeros_da_lista(self):
        self.gravar(*(relatorio(run_id(n)) for n in range(JANELA)))

        def numeros(html: str) -> str:
            return re.sub(r"<p class=\"atualizado.*?</p>", "", html)

        antes = numeros(self.get().get_data(as_text=True))
        listar = db.listar_execucoes
        nova = relatorio(
            run_id(JANELA), rejeicoes=[rejeicao(2) | {"motivo": "motivo novo"}]
        )

        def listar_e_gravar(*args):
            execucoes = listar(*args)
            self.gravar(nova)
            return execucoes

        with mock.patch.object(db, "listar_execucoes", listar_e_gravar):
            durante = numeros(self.get().get_data(as_text=True))
        self.assertEqual(durante, antes)
        depois = self.get().get_data(as_text=True)
        self.assertIn("motivo novo", depois)
        self.assertIn(f"{JANELA + 1} no histórico", depois)

    def test_lista_faz_no_maximo_5_consultas(self):
        self.gravar(*(relatorio(run_id(n)) for n in range(30)))
        consultas = []
        original = db.conectar_leitura

        def conectar_rastreado(caminho):
            conexao = original(caminho)
            conexao.set_trace_callback(consultas.append)
            return conexao

        with mock.patch.object(db, "conectar_leitura", conectar_rastreado):
            self.assertEqual(
                self.get("/painel/?status=concluido_com_rejeicoes").status_code, 200
            )
        selects = [c for c in consultas if c.lstrip().upper().startswith("SELECT")]
        self.assertLessEqual(len(selects), 5, selects)


class TestGrafico(BasePainel):
    def execucao(self, problemas: int, entregas: int = 100, **mudancas) -> dict:
        return {
            "arquivo": "entregas.csv",
            "inicio": "2026-12-18T10:00:00Z",
            "status": "concluido",
            "entregas": entregas,
            "problemas": problemas,
        } | mudancas

    def test_altura_na_escala_em_degraus_e_barra_presente_nunca_some(self):
        desenho = grafico([self.execucao(n) for n in (0, 12, 25)])
        self.assertEqual(desenho["teto"], 25)
        self.assertEqual([b["altura"] for b in desenho["barras"]], [0, 58, 120])
        self.assertEqual([b["x"] for b in desenho["barras"]], [0, 20, 40])
        self.assertEqual(
            desenho["barras"][1]["texto"],
            "entregas.csv, 18/12 10:00 UTC: 12,0% (12 de 100)",
        )
        minimo = grafico([self.execucao(1, 1_000_000), self.execucao(100)])
        self.assertEqual(minimo["barras"][0]["altura"], 1)

    def test_so_as_ultimas_30_e_contagem_adulterada_nao_passa_do_teto(self):
        desenho = grafico([self.execucao(900)] * (JANELA + 5))
        self.assertEqual(len(desenho["barras"]), JANELA)
        self.assertEqual({b["altura"] for b in desenho["barras"]}, {120})

    def test_falha_sem_entregas_tem_marca_e_texto(self):
        desenho = grafico([self.execucao(1), self.execucao(0, 0, status="falha")])
        self.assertEqual([b["falhou"] for b in desenho["barras"]], [False, True])
        self.assertIn(
            "nenhuma entrega lida, falha técnica", desenho["barras"][1]["texto"]
        )

    def test_media_do_periodo_e_a_do_resumo_e_nao_a_media_das_taxas(self):
        execucoes = [self.execucao(1, 10), self.execucao(2), self.execucao(27, 290)]
        desenho = grafico(execucoes)
        # 30 de 400; a média das três taxas daria 7,1%.
        self.assertEqual(desenho["media"], {"y": 30, "texto": "média 7,5%"})
        self.assertIn(metricas(execucoes)["problemas"], desenho["media"]["texto"])
        self.assertEqual([b["acima"] for b in desenho["barras"]], [True, False, True])
        self.assertTrue(desenho["resumo"].endswith("média 7,5%"))

    def test_barra_igual_a_media_ou_sem_entregas_nao_fica_acima(self):
        desenho = grafico([self.execucao(5), self.execucao(5), self.execucao(0, 0)])
        self.assertFalse(any(b["acima"] for b in desenho["barras"]))

    def test_media_de_contagem_adulterada_nao_passa_do_teto(self):
        self.assertEqual(grafico([self.execucao(900)])["media"]["y"], 0)

    def test_eixo_com_a_data_da_primeira_do_meio_e_da_ultima(self):
        execucoes = [
            self.execucao(1, inicio=f"2026-11-{n + 1:02}T10:00:00Z")
            for n in range(JANELA)
        ]
        datas = grafico(execucoes)["datas"]
        self.assertEqual([d["texto"] for d in datas], ["01/11", "15/11", "30/11"])
        self.assertEqual([d["x"] for d in datas], ["0.00%", "48.33%", "100.00%"])
        # Com poucas barras, as datas não cabem lado a lado.
        self.assertEqual(len(grafico(execucoes[:15])["datas"]), 2)
        self.assertEqual(len(grafico(execucoes[:7])["datas"]), 1)

    def test_eixo_ignora_horario_fora_do_formato(self):
        self.assertEqual(grafico([self.execucao(1, inicio=XSS)])["datas"], [])

    def test_sem_entregas_lidas_nao_ha_grafico(self):
        self.assertIsNone(grafico([]))
        self.assertIsNone(grafico([self.execucao(0, 0, status="falha")]))
        contagens = dict.fromkeys(relatorio()["contagens"], 0)
        self.gravar(relatorio(status="falha", contagens=contagens, rejeicoes=[]))
        html = self.get().get_data(as_text=True)
        self.assertIn("não há o que desenhar", html)
        self.assertNotIn('class="grafico"', html)

    def test_svg_na_pagina_com_rotulo_e_uma_barra_por_execucao(self):
        self.gravar(*(relatorio(run_id(n)) for n in range(JANELA + 5)))
        html = self.get().get_data(as_text=True)
        # Todas na média: nenhuma em destaque.
        self.assertEqual(html.count('class="grafico-barra"'), JANELA)
        self.assertEqual(html.count('class="grafico-media"'), 1)
        self.assertIn(">média 33,3%</text>", html)
        legenda = html.split('<ul class="grafico-legenda', 1)[1].split("</ul>")[0]
        self.assertEqual(legenda.count("<li"), 3)
        self.assertIn(
            'role="img" aria-label="Linhas com problema por execução: de 33,3%', html
        )

    def test_nome_hostil_gravado_direto_nao_sai_no_grafico(self):
        self.gravar(relatorio())
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            conexao.execute(
                "UPDATE runs SET arquivo = ?, inicio = ?, entregas = 'x', rejeitadas = ?",
                (XSS, XSS, XSS),
            )
            conexao.execute("UPDATE runs SET entregas = 3")
        html = self.get().get_data(as_text=True)
        self.assertIn(VALOR_OCULTO, html)
        self.assertNotIn("<script>", html)


class TestMotivosNaLista(BasePainel):
    def execucao(self, numero: int, *pares: tuple[str, str]) -> dict:
        rejeicoes = [
            rejeicao(n) | {"campo": campo, "motivo": motivo}
            for n, (campo, motivo) in enumerate(pares, 2)
        ]
        return relatorio(run_id(numero), rejeicoes=rejeicoes)

    def bloco(self) -> str:
        html = self.get().get_data(as_text=True)
        inicio = '<section aria-labelledby="titulo-motivos">'
        return html.split(inicio, 1)[1].split("</section>")[0]

    def test_item_com_campo_motivo_contagem_e_barra_na_escala_do_maior(self):
        pares = [("placa", "placa inválida")] * 4 + [("nf", "NF duplicada")]
        self.gravar(self.execucao(1, *pares))
        bloco = self.bloco()
        self.assertIn(
            '<h2 id="titulo-motivos">Por que as linhas foram rejeitadas</h2>', bloco
        )
        self.assertIn("Seis motivos mais comuns, nas 30 execuções.", bloco)
        itens = bloco.split("<li")[1:]
        self.assertEqual(len(itens), 2)
        for item, campo, motivo, total, largura in (
            (itens[0], "placa", "placa inválida", 4, LARGURA_BARRA),
            (itens[1], "nf", "NF duplicada", 1, LARGURA_BARRA // 4),
        ):
            self.assertIn(f'<span class="grupo-campo mono">{campo}</span>', item)
            self.assertIn(f'<span class="grupo-motivo">{motivo}</span>', item)
            self.assertIn(f'<span class="chip-contagem">{total}</span>', item)
            self.assertIn(f'<rect width="{largura}" height="4"/>', item)

    def test_so_as_30_execucoes_do_resumo(self):
        self.gravar(
            self.execucao(0, ("antigo", "fora da janela")),
            self.execucao(1, ("placa", "na janela")),
            *(self.execucao(n) for n in range(2, JANELA + 1)),
        )
        bloco = self.bloco()
        self.assertIn("na janela", bloco)
        self.assertNotIn("fora da janela", bloco)

    def test_sem_linha_rejeitada_mostra_so_o_texto_do_vazio(self):
        self.gravar(self.execucao(1))
        bloco = self.bloco()
        self.assertIn("Nenhuma linha rejeitada nas últimas 30 execuções.", bloco)
        self.assertNotIn("Seis motivos", bloco)
        self.assertNotIn("<ul", bloco)

    def test_campo_e_motivo_hostis_saem_neutralizados(self):
        self.gravar(self.execucao(1))
        longo = "A" * 5000
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            conexao.executemany(
                "INSERT INTO rejections (run_id, linha, campo, valor, motivo)"
                " VALUES (?, 2, ?, 'v', ?)",
                [(run_id(1), t, t) for t in (XSS, "a\u202eb", longo)],
            )
        bloco = self.bloco()
        self.assertEqual(bloco.count("&lt;script&gt;alert(1)&lt;/script&gt;"), 2)
        self.assertNotIn("<script", bloco)
        self.assertEqual(bloco.count("a\\u202eb"), 2)
        self.assertNotIn("\u202e", bloco)
        self.assertEqual(bloco.count("A" * (MAX_EXIBIDO - 1) + "\u2026"), 2)
        self.assertNotIn("A" * MAX_EXIBIDO, bloco)

    def test_valor_rejeitado_nao_aparece_na_pagina(self):
        dados = self.execucao(1, ("placa", "placa inválida"))
        dados["rejeicoes"][0]["valor"] = "QWE9Z87"
        self.gravar(dados)
        self.assertNotIn("QWE9Z87", self.get().get_data(as_text=True))

    def test_lista_abre_a_conexao_que_nao_le_valor(self):
        self.gravar(self.execucao(1, ("placa", "m")))
        with mock.patch.object(db, "conectar_lista", wraps=db.conectar_lista) as abrir:
            self.assertEqual(self.get().status_code, 200)
        abrir.assert_called_once_with(self.banco)

    def test_campo_e_motivo_na_mesma_linha_contagem_e_barra_fora_do_texto(self):
        self.gravar(self.execucao(1, ("placa", "placa inválida")))
        self.assertIn(
            '<li class="motivo"><span><span class="grupo-campo mono">placa</span>'
            ' <span class="grupo-motivo">placa inválida</span></span>'
            ' <span class="chip-contagem">1</span><svg class="grupo-barra"',
            self.bloco(),
        )
        self.assertNotIn("style=", self.bloco())
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertRegex(css, r"\.motivos \{[^}]*gap: 1rem;")
        self.assertRegex(css, r"\.motivo \{[^}]*overflow-wrap: anywhere;")
        barra = re.search(r"\.grupo-barra \{([^}]*)\}", css).group(1)
        self.assertIn("height: 0.25rem;", barra)
        self.assertIn("margin-top: 0.375rem;", barra)

    def test_ao_lado_do_grafico_e_uma_coluna_so_na_tela_estreita(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertRegex(
            css,
            r"\.analise \{[^}]*grid-template-columns: minmax\(0, 3fr\) minmax\(0, 2fr\);",
        )
        # A 390 px há uma coluna, que encolhe até a tela, e o texto quebra nela.
        self.assertRegex(
            css,
            r"@media \(max-width: 64rem\) \{\s*\.analise \{"
            r"[^}]*grid-template-columns: minmax\(0, 1fr\);",
        )

    def test_grafico_acompanha_a_altura_do_bloco_so_no_desktop(self):
        css = self.get("/painel/static/css/painel.css").get_data(as_text=True)
        self.assertRegex(css, r"\.grafico \{[^}]*grid-template-rows: 220px auto;")
        self.assertRegex(
            css,
            r"@media \(width > 64rem\) \{[^@]*\.grafico \{"
            r"[^}]*flex: 1;[^}]*grid-template-rows: minmax\(220px, 1fr\) auto;",
        )


class TestLinhaDaLista(BasePainel):
    def setUp(self):
        super().setUp()
        self.gravar(relatorio())
        self.html = self.get().get_data(as_text=True)
        self.corpo = self.html.split("<tbody>", 1)[1].split("</tbody>")[0]
        self.css = self.get("/painel/static/css/painel.css").get_data(as_text=True)

    def test_links_da_linha_sao_o_detalhe_e_o_pdf(self):
        for linha in self.corpo.split("</tr>")[:-1]:
            self.assertEqual(linha.count("<a "), 2, linha)
        self.assertIn(
            f'<a href="/painel/execucoes/{RUN}"'
            ' aria-label="entregas.csv, 18/12 10:00 UTC">entregas.csv</a>',
            self.corpo,
        )
        self.assertIn(
            f'<a class="baixar" href="/painel/execucoes/{RUN}/pdf"'
            ' aria-label="Baixar PDF de entregas.csv, 18/12 10:00 UTC" download>'
            "Baixar PDF</a>",
            self.corpo,
        )
        # Sem ficar por cima, o link do detalhe, que cobre a linha, o taparia.
        self.assertRegex(
            self.css,
            r"\.tabela-execucoes \.baixar \{\s*position: relative;\s*z-index: 1;",
        )

    def test_status_da_linha_sem_faixa_lateral(self):
        self.assertIn("<tr>", self.corpo)
        self.assertNotIn("faixa", self.css)
        self.assertNotIn("box-shadow: inset 4px", self.css)
        self.assertIn(
            '<span class="ponto ponto-alerta">Com rejeições</span>', self.corpo
        )

    def test_barra_svg_com_larguras_do_servidor_e_texto_ao_lado(self):
        self.assertIn(
            '<svg class="barra" width="120" height="8" viewBox="0 0 120 8"'
            ' preserveAspectRatio="none" role="img" aria-label="Proporção: 2 válidas, 1 rejeitada,'
            ' 0 falhas técnicas">',
            self.corpo,
        )
        self.assertIn(
            '<rect class="barra-validas" x="0" width="80" height="8"/>', self.corpo
        )
        self.assertIn(
            '<rect class="barra-rejeitadas" x="80" width="40" height="8"/>', self.corpo
        )
        self.assertIn(
            '<rect class="barra-falhas" x="120" width="0" height="8"/>', self.corpo
        )
        self.assertIn(
            '<span class="resultado-texto">2\u00a0válidas · 1\u00a0rejeitada</span>',
            self.corpo,
        )
        self.assertIn('<th scope="col">Resultado</th>', self.html)

    def test_css_link_grafite_linha_clicavel_e_foco_na_linha(self):
        for trecho in (
            ".tabela-execucoes th a::after {",
            "position: absolute;\n  inset: 0;",
            ".tabela-execucoes tbody tr {\n  position: relative;",
            "background: var(--cor-linha-hover);",
            ".tabela-execucoes th a:focus-visible::after {\n  outline: 3px solid var(--cor-foco);",
            ".barra-validas {\n  fill: var(--barra-validas);",
            ".resultado-texto {\n  white-space: normal;",
        ):
            with self.subTest(trecho=trecho[:40]):
                self.assertIn(trecho, self.css)

    def test_acento_so_no_foco_no_marcador_da_pagina_e_no_botao_primario(self):
        regras = re.findall(r"([^{}]+)\{([^{}]*)\}", self.css)
        usos = [
            seletor.split("*/")[-1].strip()
            for seletor, corpo in regras
            if "var(--cor-acento)" in corpo and ":root" not in seletor
        ]
        self.assertEqual(usos, ['.topo nav a[aria-current="page"]', ".botao"])
        # O marcador não depende da cor: também tem peso e régua.
        atual = self.css.split('.topo nav a[aria-current="page"] {', 1)[1]
        atual = atual.split("}")[0]
        self.assertIn("font-weight: 500;", atual)
        self.assertIn("box-shadow: inset 0 -3px 0", atual)

    def test_links_na_cor_do_texto_com_sublinhado_fino_e_deslocado(self):
        self.assertIn(
            "\na {\n  color: var(--cor-texto);\n  text-decoration-thickness: 1px;\n"
            "  text-underline-offset: 0.25em;\n}",
            self.css,
        )


class TestTextoDoResultado(unittest.TestCase):
    def contagens(self, v, r, f):
        return {"validas": v, "rejeitadas": r, "falhas_tecnicas": f}

    def test_plural_singular_e_falhas_so_quando_ha(self):
        self.assertEqual(
            texto_resultado(self.contagens(196, 4, 0)),
            "196\u00a0válidas · 4\u00a0rejeitadas",
        )
        self.assertEqual(
            texto_resultado(self.contagens(1, 1, 1)),
            "1\u00a0válida · 1\u00a0rejeitada · 1\u00a0falha\u00a0técnica",
        )
        self.assertEqual(
            texto_resultado(self.contagens(0, 0, 2)),
            "0\u00a0válidas · 0\u00a0rejeitadas · 2\u00a0falhas\u00a0técnicas",
        )

    def test_texto_curto_do_celular_com_as_falhas_a_parte(self):
        for (validas, rejeitadas, falhas), esperado in (
            ((179, 24, 2), ("179 válidas · 24 rej.", "2 falhas técnicas")),
            ((1, 1, 1), ("1 válida · 1 rej.", "1 falha técnica")),
            ((200, 0, 0), ("200 válidas · 0 rej.", "")),
            (("x", None, -1), ("0 válidas · 0 rej.", "")),
        ):
            with self.subTest(esperado=esperado):
                contagens = {
                    "validas": validas,
                    "rejeitadas": rejeitadas,
                    "falhas_tecnicas": falhas,
                }
                self.assertEqual(resultado_curto(contagens), esperado)

    def test_rotulo_da_barra_traz_as_tres_partes(self):
        self.assertEqual(
            rotulo_barra(self.contagens(1200, 0, 0)),
            "Proporção: 1.200 válidas, 0 rejeitadas, 0 falhas técnicas",
        )

    def test_contagem_fora_do_tipo_vira_zero(self):
        self.assertEqual(
            texto_resultado(self.contagens("<b>", -1, None)),
            "0\u00a0válidas · 0\u00a0rejeitadas",
        )


class TestFormatos(unittest.TestCase):
    def test_percentual_com_uma_casa_e_virgula(self):
        self.assertEqual(percentual(1, 3), "33,3%")
        self.assertEqual(percentual(0, 7), "0,0%")
        self.assertEqual(percentual(5, 5), "100,0%")
        self.assertEqual(percentual(0, 0), "0,0%")

    def test_variacao_em_pontos_percentuais(self):
        for agora, antes, texto in (
            ((1, 4), (1, 5), "+5,0 p.p. em relação às anteriores"),
            ((1, 5), (1, 4), "\u22125,0 p.p. em relação às anteriores"),
            ((1, 4), (2, 8), "igual ao período anterior"),
            ((0, 0), (1, 4), "sem período anterior para comparar"),
            ((1, 4), (0, 0), "sem período anterior para comparar"),
        ):
            with self.subTest(agora=agora, antes=antes):
                self.assertEqual(variacao(agora, antes), texto)

    def test_milhar_com_ponto(self):
        self.assertEqual(milhar(0), "0")
        self.assertEqual(milhar(1234567), "1.234.567")


class TestLargurasDaBarra(unittest.TestCase):
    def test_larguras_proporcionais_e_inteiras(self):
        self.assertEqual(
            larguras_barra(196, 4, 0),
            {"validas": 118, "rejeitadas": 2, "falhas": 0},
        )

    def test_soma_sempre_a_largura_total(self):
        for contagens in ((1, 1, 1), (7, 0, 3), (0, 5, 0), (999, 1, 1), (2, 3, 5)):
            with self.subTest(contagens=contagens):
                larguras = larguras_barra(*contagens)
                self.assertEqual(sum(larguras.values()), LARGURA_BARRA)
                for valor in larguras.values():
                    self.assertIsInstance(valor, int)
                    self.assertGreaterEqual(valor, 0)

    def test_parte_pequena_mas_presente_ganha_ao_menos_1(self):
        larguras = larguras_barra(1, 0, 100_000)
        self.assertEqual(larguras["validas"], 1)
        self.assertEqual(sum(larguras.values()), LARGURA_BARRA)

    def test_sem_contagem_a_barra_fica_vazia(self):
        self.assertEqual(
            larguras_barra(0, 0, 0), {"validas": 0, "rejeitadas": 0, "falhas": 0}
        )

    def test_contagem_fora_do_tipo_vinda_do_banco_vira_zero(self):
        self.assertEqual(
            larguras_barra("abc", -3, True),
            {"validas": 0, "rejeitadas": 0, "falhas": 0},
        )
        self.assertEqual(larguras_barra(None, 10, 2.5)["rejeitadas"], LARGURA_BARRA)


class TestDatas(BasePainel):
    def test_horario_utc_por_extenso_em_portugues(self):
        for texto, esperado in (
            ("2026-12-18T10:00:00Z", "18 de dezembro de 2026, 10:00 UTC"),
            ("2027-03-01T07:05:59Z", "1 de março de 2027, 07:05 UTC"),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(data_por_extenso(texto), esperado)

    def test_horario_fora_do_formato_sai_neutralizado(self):
        self.assertEqual(data_por_extenso("ontem\u202e"), "ontem\\u202e")
        self.assertEqual(
            data_por_extenso("2026-13-40T99:00:00Z"), "2026-13-40T99:00:00Z"
        )

    def test_horario_utc_curto(self):
        for texto, esperado in (
            ("2026-12-18T21:46:06Z", "18/12 21:46 UTC"),
            ("2027-03-01T07:05:59Z", "01/03 07:05 UTC"),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(data_curta(texto), esperado)

    def test_data_curta_nunca_levanta_e_devolve_o_texto(self):
        for texto, esperado in (
            (XSS, XSS),
            ("2026-13-40T99:00:00Z", "2026-13-40T99:00:00Z"),
            ("2026-12-18T21:46:06Z\n", "2026-12-18T21:46:06Z\\u000a"),
            ("ontem\u202e", "ontem\\u202e"),
            ("\x00", "\\u0000"),
            ("", ""),
            (None, "None"),
            (10**30, "1" + "0" * 30),
            (["x"], "['x']"),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(data_curta(texto), esperado)
        self.assertEqual(len(data_curta("9" * 100_000)), MAX_EXIBIDO)

    def test_data_hostil_sai_escapada_pelo_autoescape(self):
        with self.app.app_context():
            html = self.app.jinja_env.from_string("{{ x|curta }}").render(x=XSS)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_lista_mostra_a_data_curta_e_o_detalhe_por_extenso(self):
        self.gravar(relatorio())
        for caminho, data in (
            ("/painel/", "18/12 10:00 UTC"),
            (DETALHE, "18 de dezembro de 2026, 10:00 UTC"),
        ):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                self.assertIn(f'datetime="2026-12-18T10:00:00Z">{data}</time>', html)
        self.assertNotIn("de dezembro de", self.get().get_data(as_text=True))

    def test_cada_tela_tem_titulo_proprio_e_lang(self):
        self.gravar(relatorio())
        for caminho, titulo in (
            ("/painel/", "<title>Execuções · ops-report</title>"),
            (DETALHE, "<title>entregas.csv, 18/12 10:00 UTC · ops-report</title>"),
            ("/painel/nada", "<title>Erro 404 · ops-report</title>"),
        ):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                self.assertIn(titulo, html)
                self.assertIn('<html lang="pt-BR">', html)


CABECALHO_HTML = re.compile(r"<h([1-6])\b")


class TestAcessibilidade(BasePainel):
    def setUp(self):
        super().setUp()
        self.gravar(relatorio())
        self.css = self.get("/painel/static/css/painel.css").get_data(as_text=True)

    def test_link_para_o_conteudo_e_marcos_da_pagina(self):
        for caminho in ("/painel/", DETALHE, "/painel/nada"):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                corpo = html.split("<body>", 1)[1].lstrip()
                self.assertTrue(corpo.startswith('<a class="pular" href="#conteudo">'))
                self.assertIn('<main id="conteudo">', html)
                self.assertIn('<nav aria-label="Principal">', html)

    def test_so_a_pagina_atual_do_menu_tem_aria_current(self):
        execucoes = '<a href="/painel/"{}>Execuções</a>'
        sair = '<a href="/painel/sair"{}>Sair</a>'
        atual = ' aria-current="page"'
        for caminho, na_lista, no_sair in (
            ("/painel/", atual, ""),
            ("/painel/?status=falha", atual, ""),
            ("/painel/sair", "", atual),
            # O detalhe e o erro não são página do menu.
            (DETALHE, "", ""),
            ("/painel/nada", "", ""),
            ("/painel/?pagina=99", "", ""),
        ):
            with self.subTest(caminho=caminho):
                html = self.get(caminho).get_data(as_text=True)
                menu = html.split('<nav aria-label="Principal">', 1)[1]
                menu = menu.split("</nav>")[0]
                self.assertIn(execucoes.format(na_lista), menu)
                self.assertIn(sair.format(no_sair), menu)

    def test_cabecalhos_em_ordem_sem_pular_nivel(self):
        for caminho in ("/painel/", DETALHE):
            with self.subTest(caminho=caminho):
                niveis = [
                    int(n)
                    for n in CABECALHO_HTML.findall(
                        self.get(caminho).get_data(as_text=True)
                    )
                ]
                self.assertEqual(niveis.count(1), 1)
                self.assertEqual(niveis[0], 1)
                for anterior, atual in zip(niveis, niveis[1:]):
                    self.assertLessEqual(atual - anterior, 1)

    def test_tabela_de_rejeicoes_sem_rolagem_interna(self):
        html = self.get(DETALHE).get_data(as_text=True)
        self.assertNotIn("rolagem", html)
        # Só a lista de filtros rola sozinha; a tabela, nunca.
        for seletor, corpo in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
            if "tabela" in seletor:
                self.assertNotIn("max-height", corpo)
                self.assertNotIn("overflow-y", corpo)
        self.assertIn("<caption>", html)
        self.assertIn('<th scope="col" class="numero">Linha</th>', html)
        # Valor longo do CSV quebra dentro da célula, sem alargar a página.
        self.assertRegex(
            self.css, r"\.tabela-rejeicoes td \{[^}]*overflow-wrap: anywhere;"
        )

    def test_foco_visivel_alvos_de_44px_e_movimento_reduzido(self):
        self.assertIn(":focus-visible", self.css)
        self.assertIn("min-height: 44px", self.css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)

    def test_lista_compacta_com_texto_curto_e_o_completo_para_o_leitor(self):
        self.assertIn("@media (max-width: 64rem)", self.css)
        self.assertNotIn("attr(data-rotulo)", self.css)
        html = self.get().get_data(as_text=True)
        self.assertNotIn("data-rotulo", html)
        self.assertIn(
            '<span class="resultado-curto" aria-hidden="true">'
            "2 válidas · 1 rej.</span>",
            html,
        )
        # O texto completo só some da vista: continua para o leitor de tela.
        compacta = self.css.split("/* Lista compacta", 1)[1]
        regra = re.search(r"\.resultado-texto \{([^}]*)\}", compacta).group(1)
        self.assertIn("clip-path: inset(50%)", regra)
        self.assertNotIn("display: none", regra)
        self.assertIn(
            '<meta name="viewport" content="width=device-width, initial-scale=1">', html
        )

    def test_linha_de_falhas_so_aparece_quando_ha_falha(self):
        self.assertNotIn("resultado-falhas", self.get().get_data(as_text=True))
        contagens = relatorio()["contagens"] | {"entregas": 5, "falhas_tecnicas": 2}
        self.gravar(relatorio(run_id(1), contagens=contagens))
        html = self.get().get_data(as_text=True)
        self.assertEqual(html.count('class="resultado-falhas"'), 1)
        self.assertIn(
            '<span class="resultado-falhas" aria-hidden="true">2 falhas técnicas</span>',
            html,
        )

    def test_layout_a_390px_sem_largura_fixa_maior_que_a_tela(self):
        regras = re.findall(r"([^{}]+)\{([^{}]*)\}", self.css)
        for seletor, corpo in regras:
            for valor, unidade in re.findall(
                r"(?<![-\w])(?:min-)?width:\s*([\d.]+)(rem|px)", corpo
            ):
                px = float(valor) * (16 if unidade == "rem" else 1)
                with self.subTest(seletor=seletor.strip()[-40:]):
                    self.assertLessEqual(px, 390)
        self.assertLessEqual(LARGURA_BARRA, 200)

    def test_tabela_de_execucoes_nao_alarga_a_pagina(self):
        # Nome de até 64 caracteres, sem espaço: só cabe se puder quebrar.
        self.assertRegex(
            self.css,
            r"\.tabela-execucoes th a \{[^}]*overflow-wrap: anywhere;"
            r"[^}]*white-space: normal;",
        )
        comeco, compacta = self.css.split("/* Lista compacta", 1)
        self.assertIn("@media (max-width: 68rem) {\n  .tabela-execucoes,", compacta)
        self.assertRegex(
            compacta, r"\.tabela-execucoes td\.resultado \{[^}]*white-space: normal;"
        )
        self.assertRegex(
            compacta,
            r"@media \(max-width: 22rem\) \{[^@]*td\.resultado \{"
            r"[^}]*grid-column: 1 / -1;",
        )
        barra = re.search(r"\n\.barra \{([^}]*)\}", comeco).group(1)
        self.assertIn("width: 100%;", barra)
        self.assertIn("max-width: 140px;", barra)

    def test_no_celular_filtros_em_grade_de_duas_linhas(self):
        celular = self.css.split("/* Celular: filtros", 1)[1]
        self.assertRegex(
            celular, r"\.filtros ul \{[^}]*grid-template-columns: repeat\(6, 1fr\);"
        )
        # A contagem cabe inteira: a coluna não fica menor que o conteúdo, e em
        # 320 px os filtros vão em pares.
        self.assertRegex(celular, r"\.filtros li \{[^}]*min-width: min-content;")
        self.assertRegex(
            celular,
            r"@media \(max-width: 22rem\) \{\s*\.filtros li:nth-child\(n\) \{"
            r"\s*grid-column: span 3;",
        )
        self.assertRegex(self.css, r"\.filtros ul \{[^}]*flex-wrap: wrap;")
        self.assertRegex(self.css, r"\.grupo \{[^}]*overflow-wrap: anywhere;")

    def test_corpo_com_16px_ou_mais_e_numeros_tabulares(self):
        self.assertIn("font-size: 100%", self.css)
        self.assertIn("font-size: 1rem", self.css)
        self.assertIn("font-variant-numeric: tabular-nums", self.css)


class TestServidorReal(unittest.TestCase):
    """waitress de verdade: socket real e dono lido do /proc, sem simulação."""

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with socket.socket() as livre:
            livre.bind(("127.0.0.1", 0))
            self.porta = livre.getsockname()[1]
        self.banco = pasta / "data" / "ops.db"
        config = ConfigAPI(
            token=TOKEN,
            banco=self.banco,
            senha_painel=SENHA_PAINEL,
            segredo_painel=SEGREDO_PAINEL,
            porta=self.porta,
        )
        servidor = waitress.create_server(
            create_app(config), host="127.0.0.1", port=self.porta, **AJUSTES
        )
        threading.Thread(target=servidor.run, daemon=True).start()
        self.addCleanup(servidor.close)

    def pedir(self, caminho: str, headers: dict) -> int:
        pedido = urllib.request.Request(
            f"http://127.0.0.1:{self.porta}{caminho}", headers=headers
        )
        try:
            with urllib.request.urlopen(pedido, timeout=5) as resposta:  # nosec B310
                return resposta.status
        except urllib.error.HTTPError as erro:
            erro.close()
            return erro.code

    def test_usuario_do_programa_entra_com_a_senha(self):
        self.assertEqual(self.pedir("/painel/", CERTA), 200)
        self.assertEqual(self.pedir("/painel/", {}), 401)

    def test_downloads_simultaneos_nao_ocupam_as_threads(self):
        """Um PDF preso segura uma thread; os outros saem na hora com 503."""
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            db.gravar_relatorio(conexao, relatorio(), "2026-12-18T10:02:00Z")
        dentro, soltar = threading.Event(), threading.Event()
        self.addCleanup(soltar.set)

        def preso(_dados):
            dentro.set()
            soltar.wait(10)
            return b"%PDF-"

        codigos = []

        def baixar():
            codigos.append(self.pedir(f"{DETALHE}/pdf", CERTA))

        with mock.patch.object(painel, "pdf_do_historico", preso):
            primeiro = threading.Thread(target=baixar)
            primeiro.start()
            self.assertTrue(dentro.wait(5))
            # O dobro das threads do servidor, todos ao mesmo tempo.
            outros = [
                threading.Thread(target=baixar) for _ in range(2 * AJUSTES["threads"])
            ]
            for pedido in outros:
                pedido.start()
            for pedido in outros:
                pedido.join(5)
            self.assertEqual(codigos, [503] * len(outros))
            self.assertEqual(self.pedir("/painel/", CERTA), 200)
            soltar.set()
            primeiro.join(5)
        self.assertEqual(codigos[-1], 200)

    def test_outro_usuario_recebe_403_mesmo_com_a_senha(self):
        with mock.patch.object(dono, "uid_da_conexao", return_value=os.getuid() + 1):
            self.assertEqual(self.pedir("/painel/", CERTA), 403)
            self.assertEqual(self.pedir("/health", {}), 403)


class TestSair(BasePainel):
    limites = {}

    def test_sair_responde_401_com_desafio_para_o_navegador_esquecer(self):
        resposta = self.get("/painel/sair")
        self.assertPaginaGenerica(resposta, 401)
        self.assertTrue(resposta.headers["WWW-Authenticate"].startswith("Basic realm="))
        self.assertIn("Você saiu do painel", resposta.get_data(as_text=True))

    def test_toda_pagina_tem_o_link_sair(self):
        self.assertIn('href="/painel/sair"', self.get().get_data(as_text=True))

    def test_sair_com_a_senha_certa_nao_gasta_o_limite(self):
        for _ in range(10):
            self.assertEqual(self.get("/painel/sair").status_code, 401)
        self.assertEqual(self.get().status_code, 200)
        errada = basic(USUARIO, "errada-errada-errada")
        self.assertEqual(self.get(headers=errada).status_code, 401)

    def test_sair_sem_a_senha_conta_no_limite(self):
        errada = basic(USUARIO, "errada-errada-errada")
        codigos = [
            self.get("/painel/sair", headers=errada).status_code for _ in range(7)
        ]
        self.assertEqual(codigos[:5], [401] * 5)
        self.assertEqual(codigos[-1], 429)
        self.assertNotIn(
            "Você saiu", self.get("/painel/sair", headers={}).get_data(as_text=True)
        )

    def test_sair_so_aceita_get(self):
        for metodo in ("post", "put", "delete"):
            with self.subTest(metodo=metodo):
                resposta = getattr(self.cliente, metodo)("/painel/sair", headers=CERTA)
                self.assertEqual(resposta.status_code, 405)


class TestPainelDesligado(unittest.TestCase):
    def test_sem_senha_o_painel_nao_existe(self):
        with tempfile.TemporaryDirectory() as pasta:
            app = create_app(ConfigAPI(token=TOKEN, banco=Path(pasta) / "ops.db"))
            app.test_client_class = ClienteLocal
            resposta = app.test_client().get("/painel/", headers=CERTA)
        self.assertEqual(resposta.status_code, 404)
        self.assertNotIn("painel.lista", app.view_functions)


class TestLimiteDoPainel(BasePainel):
    limites = {}

    def test_muitas_senhas_erradas_chegam_a_429(self):
        errada = basic(USUARIO, "errada-errada-errada")
        codigos = [self.get(headers=errada).status_code for _ in range(8)]
        self.assertEqual(codigos[:5], [401] * 5)
        self.assertEqual(codigos[-1], 429)
        self.assertPaginaGenerica(self.get(), 429)

    def test_acessos_certos_nao_gastam_o_limite_de_401(self):
        for _ in range(10):
            self.assertEqual(self.get().status_code, 200)


if __name__ == "__main__":
    unittest.main()

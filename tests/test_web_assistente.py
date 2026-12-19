import asyncio
import contextlib
import html as html_lib
import json
import re
import unittest
from pathlib import Path

from ops_report import mcp_server
from ops_report.web import assistente, db
from tests.test_web_db import relatorio
from tests.test_web_painel import CERTA, DETALHE, RUN, BasePainel, rejeicao, run_id

PAGINA = "/painel/assistente"


class BaseAssistente(BasePainel):
    def html(self) -> str:
        resposta = self.get(PAGINA)
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_data(as_text=True)


class TestToolsIguaisAsDoServidor(unittest.TestCase):
    """A lista do painel é escrita à mão: aqui ela é comparada com o servidor."""

    def setUp(self):
        self.servidor = mcp_server.criar_servidor(Path("/nao-existe/ops.db"))

    def test_nomes_parametros_e_obrigatorios(self):
        reais = {
            tool.name: (
                list(tool.input_schema.get("properties", {})),
                tool.input_schema.get("required", []),
            )
            for tool in asyncio.run(self.servidor.list_tools())
        }
        escritos = {
            tool["nome"]: (
                [nome for nome, _ in tool["parametros"]],
                [n for n, texto in tool["parametros"] if "obrigatório" in texto],
            )
            for tool in assistente.TOOLS
        }
        self.assertEqual(escritos, reais)

    def test_texto_do_limite_usa_os_valores_do_servidor(self):
        esperado = (
            f"de 1 a {mcp_server.MAX_LIMITE}; sem ele, {mcp_server.LIMITE_PADRAO}"
        )
        textos = [
            texto
            for tool in assistente.TOOLS
            for nome, texto in tool["parametros"]
            if nome == "limite"
        ]
        self.assertEqual(textos, [esperado] * 2)

    def test_resource_e_prompt(self):
        recursos = asyncio.run(self.servidor.list_resources())
        self.assertEqual([str(r.uri) for r in recursos], [assistente.RECURSO])
        prompts = asyncio.run(self.servidor.list_prompts())
        self.assertEqual([p.name for p in prompts], [assistente.PROMPT])


class TestPagina(BaseAssistente):
    def test_exige_o_mesmo_login_e_so_aceita_leitura(self):
        self.assertPaginaGenerica(self.get(PAGINA, headers={}), 401)
        for metodo in ("post", "put", "patch", "delete"):
            with self.subTest(metodo=metodo):
                resposta = getattr(self.cliente, metodo)(PAGINA, headers=CERTA, data={})
                self.assertEqual(resposta.status_code, 405)

    def test_menu_marca_a_pagina_atual(self):
        html = self.html()
        self.assertIn(f'<a href="{PAGINA}" aria-current="page">Assistente</a>', html)
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertIn(f'<a href="{PAGINA}">Assistente</a>', self.get().text)

    def test_mostra_as_tools_o_resource_e_o_prompt(self):
        html = self.html()
        for tool in assistente.TOOLS:
            with self.subTest(tool=tool["nome"]):
                self.assertIn(f'<h3 class="mono">{tool["nome"]}</h3>', html)
                for nome, texto in tool["parametros"]:
                    self.assertIn(f'<dt class="mono">{nome}</dt><dd>{texto}</dd>', html)
        self.assertIn(assistente.RECURSO, html)
        self.assertIn(assistente.PROMPT, html)


class TestConsultas(BaseAssistente):
    def test_historico_vazio_mostra_o_comando_e_nenhuma_consulta(self):
        html = self.html()
        self.assertIn("O histórico está vazio", html)
        self.assertIn("python -m ops_report executar", html)
        self.assertNotIn('class="consultas"', html)

    def test_tres_perguntas_com_o_resultado_do_historico(self):
        self.gravar(relatorio(RUN, rejeicoes=[rejeicao(4, "ZZZ")]))
        html = self.html()
        self.assertIn("listar_execucoes(limite=3)", html)
        self.assertIn(f'href="{DETALHE}"', html)
        self.assertIn(f'detalhe_execucao(run_id="{RUN}")', html)
        self.assertIn("placa inválida: 1", html)
        self.assertIn(
            f'listar_rejeicoes(run_id="{RUN}", campo="placa", limite=5)', html
        )
        self.assertIn('<span class="mono">linha 4</span>', html)
        self.assertIn('<span class="mono">ZZZ</span>', html)

    def test_execucao_sem_rejeicao_diz_isso_e_omite_a_terceira_pergunta(self):
        self.gravar(relatorio(RUN, rejeicoes=[]))
        html = self.html()
        self.assertIn("Nenhuma rejeição na última execução.", html)
        self.assertNotIn("listar_rejeicoes(run_id", html)

    def test_consultas_tem_teto_de_itens(self):
        muitas = [
            {"linha": n, "campo": "placa", "valor": "v", "motivo": f"motivo {n}"}
            for n in range(2, 40)
        ]
        self.gravar(*(relatorio(run_id(n), rejeicoes=muitas) for n in range(8)))
        with contextlib.closing(db.conectar(self.banco)) as conexao:
            c = assistente.consultas(conexao)
        self.assertEqual(len(c["execucoes"]), assistente.EXECUCOES_NO_EXEMPLO)
        self.assertEqual(len(c["grupos"]), assistente.ITENS_NO_EXEMPLO)
        self.assertEqual(len(c["rejeicoes"]), assistente.ITENS_NO_EXEMPLO)
        for teto in (assistente.EXECUCOES_NO_EXEMPLO, assistente.ITENS_NO_EXEMPLO):
            self.assertLessEqual(teto, mcp_server.MAX_LIMITE)

    def test_so_sugere_campo_que_a_tool_aceita(self):
        self.assertEqual(assistente.CAMPOS, mcp_server.CAMPOS_REJEICAO)
        hostil = {"linha": 2, "campo": "outro", "valor": "v", "motivo": "m"}
        self.gravar(relatorio(RUN, rejeicoes=[hostil]))
        self.assertNotIn("listar_rejeicoes(run_id", self.html())


class TestConexao(BaseAssistente):
    def test_configuracao_e_json_com_caminho_generico(self):
        html = self.html()
        bloco = re.search(
            r'<pre class="mono bloco-codigo"><code>(.*?)</code>', html, re.S
        )
        servidor = json.loads(html_lib.unescape(bloco.group(1)))["mcpServers"][
            "ops-report"
        ]
        self.assertEqual(servidor["args"], ["-m", "ops_report.mcp_server"])
        self.assertEqual(servidor["cwd"], "/caminho/do/ops-report")
        self.assertTrue(servidor["command"].startswith(servidor["cwd"] + "/"))

    def test_nao_revela_caminho_usuario_nem_segredo(self):
        html = self.html()
        pasta_real = str(Path(mcp_server.__file__).resolve().parent.parent)
        for segredo in (
            pasta_real,
            str(Path.home()),
            str(self.banco),
            self.config.token,
            self.config.senha_painel,
        ):
            self.assertNotIn(segredo, html)


class TestDadoHostil(BaseAssistente):
    HOSTIS = ("<script>alert(1)</script>", '"><img src=x onerror=alert(1)>')
    ESCAPADOS = (
        "&lt;script&gt;alert(1)&lt;/script&gt;",
        "&#34;&gt;&lt;img src=x onerror=alert(1)&gt;",
    )

    def gravar_hostil(self, hostil: str) -> None:
        self.gravar(
            relatorio(RUN, rejeicoes=[dict(rejeicao(2, hostil), motivo=hostil)])
        )

    def test_texto_hostil_aparece_como_texto_nas_tres_paginas(self):
        for n, (hostil, escapado) in enumerate(zip(self.HOSTIS, self.ESCAPADOS)):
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
            for caminho in ("/painel/", f"/painel/execucoes/{execucao}", PAGINA):
                with self.subTest(caminho=caminho, hostil=hostil):
                    html = self.get(caminho).get_data(as_text=True)
                    self.assertIn(escapado, html)
                    self.assertNotIn(hostil, html)
                    self.assertNotIn("<script>", html)
                    self.assertNotIn("<img", html)

    def test_invisivel_do_csv_sai_como_escape(self):
        self.gravar_hostil("a\u202eb\u200bc")
        html = self.html()
        self.assertIn("a\\u202eb\\u200bc", html)
        self.assertNotIn("\u202e", html)
        self.assertNotIn("\u200b", html)


if __name__ == "__main__":
    unittest.main()

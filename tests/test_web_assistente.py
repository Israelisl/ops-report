import asyncio
import unittest
from pathlib import Path

from ops_report import mcp_server
from ops_report.web import assistente
from tests.test_web_painel import CERTA, BasePainel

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
                resposta = getattr(self.cliente, metodo)(
                    PAGINA, headers=CERTA, data={}
                )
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


if __name__ == "__main__":
    unittest.main()

import unittest

from ops_report import logs


class TesteInterpretarLinha(unittest.TestCase):
    def test_linha_do_gerador_vira_grupos_nomeados(self):
        registro = logs.interpretar_linha(
            "2026-12-01 06:15:42 ERROR Falha na balança: sem resposta da balança 2"
        )
        self.assertEqual(
            registro,
            {
                "data": "2026-12-01",
                "hora": "06:15:42",
                "nivel": "ERROR",
                "mensagem": "Falha na balança: sem resposta da balança 2",
            },
        )

    def test_os_tres_niveis_sao_aceitos(self):
        for nivel in ("INFO", "WARNING", "ERROR"):
            with self.subTest(nivel=nivel):
                registro = logs.interpretar_linha(f"2026-12-01 07:00:00 {nivel} ok")
                self.assertEqual(registro["nivel"], nivel)

    def test_linhas_fora_do_padrao_devolvem_none(self):
        casos = (
            "",
            "texto solto",
            "2026-12-01 06:15:42 DEBUG nível desconhecido",
            "2026-12-01 06:15:42 info nível em minúsculas",
            "2026-12-01 06:15:42 ERROR",
            "2026-12-01 06:15:42 ERROR ",
            "2026-12-01T06:15:42 ERROR separador ISO",
            "01/12/2026 06:15:42 ERROR data em outro formato",
            " 2026-12-01 06:15:42 ERROR espaço no início",
            "2026-12-01 06:15:42  ERROR espaço duplo",
            "2026-12-01 06:15:42 ERROR controle \x1b[31m no texto",
            "2026-12-01 06:15:42 ERROR " + "x" * logs.TAMANHO_MAXIMO_LINHA,
        )
        for linha in casos:
            with self.subTest(linha=linha[:60]):
                self.assertIsNone(logs.interpretar_linha(linha))

    def test_data_ou_hora_inexistente_fica_fora_do_padrao(self):
        for linha in (
            "2026-02-30 06:00:00 INFO dia que não existe",
            "2026-12-01 24:00:00 INFO hora que não existe",
            "2026-12-01 06:60:00 INFO minuto que não existe",
        ):
            with self.subTest(linha=linha):
                self.assertIsNone(logs.interpretar_linha(linha))


class TesteTipoErro(unittest.TestCase):
    def test_tipo_e_o_texto_antes_dos_dois_pontos(self):
        self.assertEqual(
            logs.tipo_erro("Falha de conexão: tempo esgotado no terminal 3"),
            "Falha de conexão",
        )

    def test_mensagem_sem_tipo_reconhecivel_vira_outros(self):
        for mensagem in (
            "erro sem dois pontos",
            ": começa com dois pontos",
            "Falha 42: tipo com número",
            "<script>alert(1)</script>: tipo com marcação",
        ):
            with self.subTest(mensagem=mensagem):
                self.assertEqual(logs.tipo_erro(mensagem), logs.TIPO_OUTROS)


if __name__ == "__main__":
    unittest.main()

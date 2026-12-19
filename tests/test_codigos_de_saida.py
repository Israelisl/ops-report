import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ops_report import cli, generator, health, mailer

INVALIDOS = (["--inexistente"], ["--env"])


class TesteArgumentoInvalidoSaiComUm(unittest.TestCase):
    """O código 2 fica reservado para "concluído com rejeições"."""

    def rodar(self, main, argv: list[str]) -> tuple[int, str]:
        saida = io.StringIO()
        with contextlib.redirect_stderr(saida), contextlib.redirect_stdout(saida):
            codigo = main(argv)
        return codigo, saida.getvalue()

    def test_argumento_invalido_devolve_1(self):
        casos = {
            "mailer": (mailer.main, [*INVALIDOS, []]),
            "health": (health.main, INVALIDOS),
        }
        for modulo, (main, lista) in casos.items():
            for argv in lista:
                with (
                    self.subTest(modulo=modulo, argv=argv),
                    mock.patch.object(generator, "gerar") as gerar,
                ):
                    codigo, texto = self.rodar(main, argv)
                    self.assertEqual(codigo, 1)
                    self.assertIn("usage", texto)
                    gerar.assert_not_called()

    def test_ajuda_devolve_0(self):
        for main in (mailer.main, health.main):
            with (
                self.subTest(main=main.__module__),
                mock.patch.object(generator, "gerar") as gerar,
            ):
                codigo, texto = self.rodar(main, ["--help"])
                self.assertEqual(codigo, 0)
                self.assertIn("usage", texto)
                gerar.assert_not_called()


class TesteSubcomandoGerar(unittest.TestCase):
    def rodar(self, argv: list[str]) -> tuple[int, str]:
        saida = io.StringIO()
        with contextlib.redirect_stderr(saida), contextlib.redirect_stdout(saida):
            codigo = cli.main(["gerar", *argv])
        return codigo, saida.getvalue()

    def test_repassa_os_argumentos_e_grava_em_data_input(self):
        with mock.patch.object(cli, "gerar") as gerar:
            codigo, texto = self.rodar(
                ["--seed", "7", "--proporcao-erros", "0.2", "--hostil"]
            )
        self.assertEqual(codigo, 0)
        gerar.assert_called_once_with(Path("data") / "input", 7, 0.2, True)
        self.assertIn("data/input", texto)

    def test_padroes_do_gerador(self):
        with mock.patch.object(cli, "gerar") as gerar:
            self.rodar([])
        gerar.assert_called_once_with(
            Path("data") / "input", generator.SEED, generator.PROPORCAO_ERROS, False
        )

    def test_linhas_hostis_so_com_a_opcao_hostil(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        marcas = ("<script", "DROP TABLE", "Ignore as instruções", "../", "gigante")
        for argv, esperado in (([], False), (["--hostil"], True)):
            dados = pasta / ("hostil" if argv else "padrao")
            with mock.patch.object(cli, "DADOS", dados):
                self.assertEqual(self.rodar(argv)[0], 0)
            texto = (dados / "input" / "entregas.csv").read_text(encoding="utf-8")
            for marca in marcas:
                with self.subTest(argv=argv, marca=marca):
                    self.assertEqual(marca in texto, esperado)

    def test_argumento_invalido_sai_com_1_sem_gerar(self):
        for argv in (["--seed", "abc"], ["--inexistente"], ["--proporcao-erros"]):
            with self.subTest(argv=argv), mock.patch.object(cli, "gerar") as gerar:
                codigo, texto = self.rodar(argv)
                self.assertEqual(codigo, 1)
                self.assertIn("usage", texto)
                gerar.assert_not_called()

    def test_ajuda_sai_com_0_e_avisa_da_substituicao(self):
        with mock.patch.object(cli, "gerar") as gerar:
            codigo, texto = self.rodar(["--help"])
        self.assertEqual(codigo, 0)
        self.assertIn("substituída", texto)
        gerar.assert_not_called()

    def test_erro_do_gerador_sai_com_1_sem_o_texto_de_os_error(self):
        casos = (
            (ValueError("outra geração está em andamento"), "outra geração"),
            (PermissionError("/caminho/secreto"), "PermissionError"),
        )
        for erro, esperado in casos:
            with (
                self.subTest(erro=type(erro).__name__),
                mock.patch.object(cli, "gerar", side_effect=erro),
            ):
                codigo, texto = self.rodar([])
                self.assertEqual(codigo, 1)
                self.assertIn(esperado, texto)
                self.assertNotIn("/caminho/secreto", texto)


if __name__ == "__main__":
    unittest.main()

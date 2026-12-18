import contextlib
import io
import unittest
from unittest import mock

from ops_report import generator, health, mailer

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
            "generator": (generator.main, [*INVALIDOS, ["--seed", "abc"]]),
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
        for main in (mailer.main, health.main, generator.main):
            with (
                self.subTest(main=main.__module__),
                mock.patch.object(generator, "gerar") as gerar,
            ):
                codigo, texto = self.rodar(main, ["--help"])
                self.assertEqual(codigo, 0)
                self.assertIn("usage", texto)
                gerar.assert_not_called()

    def test_gerador_repassa_os_argumentos(self):
        with mock.patch.object(generator, "gerar") as gerar:
            codigo, _ = self.rodar(generator.main, ["--seed", "7", "--maliciosos"])
        self.assertEqual(codigo, 0)
        _, seed, proporcao, maliciosos = gerar.call_args.args
        self.assertEqual(
            (seed, proporcao, maliciosos), (7, generator.PROPORCAO_ERROS, True)
        )


if __name__ == "__main__":
    unittest.main()

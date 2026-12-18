import os
import tempfile
import unittest
from pathlib import Path

from ops_report import images


class BaseComPastas(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.origem = self.raiz / "imagens"
        self.origem.mkdir()


class TesteResolverCaminho(BaseComPastas):
    def test_nome_valido_resolve_dentro_da_pasta(self):
        (self.origem / "comprovante_001.jpg").write_bytes(b"x")
        caminho = images.resolver_caminho(self.origem, "comprovante_001.jpg")
        self.assertEqual(caminho, (self.origem / "comprovante_001.jpg").resolve())

    def test_path_traversal_e_recusado(self):
        for nome in (
            "../../etc/passwd",
            "/etc/passwd",
            "..",
            "sub/foto.jpg",
            "foto.jpg\x00.png",
        ):
            with self.subTest(nome=nome):
                with self.assertRaisesRegex(images.ImagemInvalida, "nome inválido"):
                    images.resolver_caminho(self.origem, nome)

    def test_link_simbolico_para_fora_da_pasta_e_recusado(self):
        fora = self.raiz / "segredo.jpg"
        fora.write_bytes(b"x")
        os.symlink(fora, self.origem / "atalho.jpg")
        with self.assertRaisesRegex(images.ImagemInvalida, "fora da pasta"):
            images.resolver_caminho(self.origem, "atalho.jpg")

    def test_arquivo_inexistente_e_recusado(self):
        with self.assertRaisesRegex(images.ImagemInvalida, "não encontrado"):
            images.resolver_caminho(self.origem, "nao_existe.jpg")


if __name__ == "__main__":
    unittest.main()

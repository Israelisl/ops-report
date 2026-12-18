import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from ops_report import generator, images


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


def salvar(caminho: Path, formato: str, tamanho=(80, 60), modo="RGB") -> Path:
    Image.new(modo, tamanho, "white").save(caminho, formato)
    return caminho


class TesteAbrirImagem(BaseComPastas):
    def test_jpeg_e_png_validos_abrem_com_pixels_carregados(self):
        for nome, formato in (("a.jpg", "JPEG"), ("b.jpeg", "JPEG"), ("c.png", "PNG")):
            with self.subTest(nome=nome):
                imagem = images.abrir_imagem(salvar(self.origem / nome, formato))
                self.assertEqual(imagem.format, formato)
                self.assertEqual(imagem.size, (80, 60))

    def test_limite_de_pixels_do_pillow_e_o_do_projeto(self):
        self.assertEqual(Image.MAX_IMAGE_PIXELS, images.MAX_PIXELS)

    def test_arquivo_acima_do_limite_de_bytes_e_recusado_antes_de_abrir(self):
        caminho = salvar(self.origem / "a.jpg", "JPEG")
        with (
            mock.patch.object(images, "MAX_BYTES_IMAGEM", 10),
            mock.patch.object(images.Image, "open") as abrir,
        ):
            with self.assertRaisesRegex(images.ImagemInvalida, "bytes"):
                images.abrir_imagem(caminho)
        abrir.assert_not_called()

    def test_conteudo_que_nao_e_jpeg_nem_png_e_recusado(self):
        texto = self.origem / "texto.jpg"
        texto.write_text("root:x:0:0:root:/root:/bin/bash\n")
        gif = salvar(self.origem / "animacao.png", "GIF")
        for caminho in (texto, gif):
            with self.subTest(arquivo=caminho.name):
                with self.assertRaisesRegex(
                    images.ImagemInvalida, "não é JPEG nem PNG"
                ):
                    images.abrir_imagem(caminho)

    def test_extensao_que_nao_confere_com_o_conteudo_e_recusada(self):
        caminho = salvar(self.origem / "disfarcada.jpg", "PNG")
        with self.assertRaisesRegex(images.ImagemInvalida, "não confere"):
            images.abrir_imagem(caminho)

    def test_imagem_corrompida_e_recusada(self):
        inteira = salvar(self.origem / "inteira.jpg", "JPEG", tamanho=(400, 300))
        dados = inteira.read_bytes()
        cortada = self.origem / "cortada.jpg"
        cortada.write_bytes(dados[: len(dados) // 2])
        with self.assertRaisesRegex(images.ImagemInvalida, "corrompida"):
            images.abrir_imagem(cortada)

    def test_bomba_de_descompressao_e_recusada(self):
        # Acima do dobro do limite o Pillow levanta erro; entre 1x e 2x, só avisa.
        for lado in (generator.LADO_GIGANTE, 5_500):
            with self.subTest(lado=lado):
                caminho = self.origem / f"gigante_{lado}.png"
                caminho.write_bytes(generator.criar_png_gigante(lado))
                with self.assertRaisesRegex(images.ImagemInvalida, "limite de pixels"):
                    images.abrir_imagem(caminho)

    def test_tamanho_e_conferido_antes_de_carregar_os_pixels(self):
        caminho = salvar(self.origem / "a.png", "PNG")
        with (
            mock.patch.object(images, "MAX_PIXELS", 100),
            mock.patch.object(images.Image.Image, "load") as carregar,
        ):
            with self.assertRaisesRegex(images.ImagemInvalida, "limite de pixels"):
                images.abrir_imagem(caminho)
        carregar.assert_not_called()


if __name__ == "__main__":
    unittest.main()

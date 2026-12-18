import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from ops_report import arquivos, generator, images
from tests.apoio import limite_de_tempo, umask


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


def cortar_ao_meio(caminho: Path) -> Path:
    dados = salvar(caminho, "JPEG", tamanho=(400, 300)).read_bytes()
    caminho.write_bytes(dados[: len(dados) // 2])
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
        cortada = cortar_ao_meio(self.origem / "cortada.jpg")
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

    def test_fifo_no_lugar_da_foto_e_recusada_sem_bloquear(self):
        # resolver_caminho confere is_file(), mas a foto pode virar FIFO depois.
        caminho = self.origem / "a.jpg"
        os.mkfifo(caminho)
        with (
            limite_de_tempo(5),
            self.assertRaisesRegex(images.ImagemInvalida, "não é um arquivo comum"),
        ):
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


class TesteParaRgb(unittest.TestCase):
    def test_transparencia_vira_fundo_branco(self):
        rgba = Image.new("RGBA", (2, 1), (255, 0, 0, 255))
        rgba.putpixel((1, 0), (0, 0, 0, 0))
        la = Image.new("LA", (2, 1), (0, 255))
        la.putpixel((1, 0), (0, 0))
        paleta = Image.new("P", (2, 1), 0)
        paleta.putpalette([255, 0, 0, 0, 0, 0])
        paleta.putpixel((1, 0), 1)
        paleta.info["transparency"] = 1
        for imagem, cor in (
            (rgba, (255, 0, 0)),
            (la, (0, 0, 0)),
            (paleta, (255, 0, 0)),
        ):
            with self.subTest(modo=imagem.mode):
                rgb = images.para_rgb(imagem)
                self.assertEqual(rgb.mode, "RGB")
                self.assertEqual(rgb.getpixel((0, 0)), cor)
                self.assertEqual(rgb.getpixel((1, 0)), (255, 255, 255))

    def test_imagem_sem_transparencia_so_muda_de_modo(self):
        for modo in ("L", "1", "CMYK", "RGB"):
            with self.subTest(modo=modo):
                self.assertEqual(images.para_rgb(Image.new(modo, (3, 3))).mode, "RGB")


class TesteProcessarImagens(BaseComPastas):
    def setUp(self):
        super().setUp()
        self.saida = self.raiz / "saida"

    def processar(self, nomes):
        return images.processar_imagens(self.origem, nomes, self.saida)

    def test_pastas_de_saida_e_ancestrais_saem_em_0750_mesmo_com_umask_zero(self):
        saida = self.raiz / "a" / "b" / "saida"
        with umask(0):
            images.processar_imagens(self.origem, [], saida)
        for pasta in (
            self.raiz / "a",
            self.raiz / "a" / "b",
            saida,
            saida / "miniaturas",
        ):
            with self.subTest(pasta=pasta.name):
                self.assertEqual(stat.S_IMODE(pasta.stat().st_mode), 0o750)

    def test_metadados_da_foto_de_entrada_nao_passam_para_a_saida(self):
        exif = Image.Exif()
        exif[0x010E] = "EXIF-HOSTIL"
        Image.new("RGB", (50, 50), "red").save(
            self.origem / "a.jpg",
            "JPEG",
            comment="<script>COMENTARIO-HOSTIL</script>\u202e".encode(),
            exif=exif,
            icc_profile=b"ICC-HOSTIL" * 10,
        )
        resultado = self.processar(["a.jpg"])
        self.assertEqual(resultado.rejeicoes, [])
        for caminho in (self.saida / "a.jpg", self.saida / "miniaturas" / "a.jpg"):
            with self.subTest(saida=caminho.parent.name):
                conteudo = caminho.read_bytes()
                for marca in (b"HOSTIL", b"\xe2\x80\xae", b"Exif"):
                    self.assertNotIn(marca, conteudo)
                with Image.open(caminho) as gravada:
                    self.assertNotIn("comment", gravada.info)
                    self.assertNotIn("exif", gravada.info)
                    self.assertNotIn("icc_profile", gravada.info)

    def test_grava_jpeg_reduzido_e_miniatura_mantendo_a_proporcao(self):
        salvar(self.origem / "larga.png", "PNG", tamanho=(3200, 1600), modo="RGBA")
        resultado = self.processar(["larga.png"])
        self.assertEqual(resultado.rejeicoes, [])
        [processada] = resultado.processadas
        self.assertEqual(processada.imagem, self.saida / "larga.jpg")
        self.assertEqual(processada.miniatura, self.saida / "miniaturas" / "larga.jpg")
        with Image.open(processada.imagem) as imagem:
            self.assertEqual((imagem.format, imagem.size), ("JPEG", (1600, 800)))
        with Image.open(processada.miniatura) as miniatura:
            self.assertEqual((miniatura.format, miniatura.size), ("JPEG", (200, 100)))

    def test_imagem_pequena_nao_e_ampliada(self):
        salvar(self.origem / "pequena.jpg", "JPEG", tamanho=(120, 90))
        [processada] = self.processar(["pequena.jpg"]).processadas
        with Image.open(processada.imagem) as imagem:
            self.assertEqual(imagem.size, (120, 90))

    def test_originais_nao_sao_alterados(self):
        original = salvar(self.origem / "foto.jpg", "JPEG", tamanho=(2400, 1800))
        antes = original.read_bytes()
        self.processar(["foto.jpg"])
        self.assertEqual(original.read_bytes(), antes)
        self.assertEqual(sorted(p.name for p in self.origem.iterdir()), ["foto.jpg"])

    def test_pasta_de_saida_nao_pode_se_misturar_com_a_de_origem(self):
        for saida in (self.origem, self.origem / "saida", self.raiz):
            with self.subTest(saida=saida):
                with self.assertRaises(ValueError):
                    images.processar_imagens(self.origem, [], saida)

    def test_lote_misto_e_processado_ate_o_fim(self):
        salvar(self.origem / "boa.jpg", "JPEG")
        cortar_ao_meio(self.origem / "corrompida.jpg")
        (self.origem / "falsa.png").write_text("não sou imagem")
        (self.origem / "gigante.png").write_bytes(generator.criar_png_gigante())
        nomes = [
            "boa.jpg",
            "corrompida.jpg",
            "falsa.png",
            "gigante.png",
            "../../etc/passwd",
            "..",
            "sumida.jpg",
        ]
        with self.assertLogs("ops_report.images", "WARNING") as logs:
            resultado = self.processar(nomes)
        self.assertEqual([p.nome for p in resultado.processadas], ["boa.jpg"])
        motivos = {r.nome: r.motivo for r in resultado.rejeicoes}
        self.assertEqual(list(motivos), nomes[1:])
        self.assertIn("corrompida", motivos["corrompida.jpg"])
        self.assertIn("não é JPEG nem PNG", motivos["falsa.png"])
        self.assertIn("limite de pixels", motivos["gigante.png"])
        self.assertIn("nome inválido", motivos["../../etc/passwd"])
        self.assertIn("nome inválido", motivos[".."])
        self.assertIn("não encontrado", motivos["sumida.jpg"])
        self.assertIn("'../../etc/passwd'", "\n".join(logs.output))

    def test_erro_inesperado_numa_foto_nao_derruba_o_lote(self):
        salvar(self.origem / "a.jpg", "JPEG")
        salvar(self.origem / "b.jpg", "JPEG")
        abrir_original = images.abrir_imagem

        def abrir(caminho):
            if caminho.name == "a.jpg":
                raise RuntimeError("falha qualquer")
            return abrir_original(caminho)

        with (
            mock.patch.object(images, "abrir_imagem", side_effect=abrir),
            self.assertLogs("ops_report.images", "WARNING"),
        ):
            resultado = self.processar(["a.jpg", "b.jpg"])
        self.assertEqual([p.nome for p in resultado.processadas], ["b.jpg"])
        self.assertEqual(
            resultado.rejeicoes,
            [images.RejeicaoImagem("a.jpg", images.MOTIVO_ERRO_INESPERADO)],
        )

    def test_erro_inesperado_registra_so_o_tipo_sem_a_mensagem(self):
        salvar(self.origem / "a.jpg", "JPEG")
        mensagem = "/home/fulano/segredo.txt \u202e\nERROR falso"
        with (
            mock.patch.object(
                images, "abrir_imagem", side_effect=RuntimeError(mensagem)
            ),
            self.assertLogs("ops_report.images", "DEBUG") as logs,
        ):
            resultado = self.processar(["a.jpg"])
        self.assertEqual(resultado.rejeicoes[0].motivo, "erro inesperado")
        texto = "\n".join(logs.output)
        self.assertIn("RuntimeError", texto)
        for trecho in ("fulano", "segredo", "\u202e", "ERROR falso", "\\u202e"):
            self.assertNotIn(trecho, texto)
        self.assertTrue(all(r.exc_info is None for r in logs.records))

    def test_rejeicoes_acima_do_teto_de_log_viram_uma_linha_de_resumo(self):
        nomes = [f"sumida{i}.jpg" for i in range(5)]
        with (
            mock.patch.object(images, "MAX_LINHAS_LOG", 2),
            self.assertLogs("ops_report.images", "DEBUG") as logs,
        ):
            resultado = self.processar(nomes)
        self.assertEqual(len(resultado.rejeicoes), 5)
        self.assertEqual(len(logs.records), 3)
        self.assertIn("3 foto(s) rejeitada(s) sem linha própria", logs.output[-1])
        self.assertIn("teto de 2", logs.output[-1])

    def test_teto_padrao_de_linhas_de_log(self):
        self.assertEqual(images.MAX_LINHAS_LOG, 100)

    def test_origem_trocada_por_link_entre_conferencia_e_leitura_e_recusada(self):
        salvar(self.origem / "a.jpg", "JPEG")
        fora = self.raiz / "fora"
        fora.mkdir()
        salvar(fora / "a.jpg", "JPEG", tamanho=(31, 17))
        ler_real = images.ler_arquivo_comum

        def trocar_e_ler(caminho, maximo):
            os.rename(self.origem, self.raiz / "movida")
            os.symlink(fora, self.origem)
            return ler_real(caminho, maximo)

        with (
            mock.patch.object(images, "ler_arquivo_comum", trocar_e_ler),
            self.assertLogs("ops_report.images", "WARNING"),
        ):
            resultado = self.processar(["a.jpg"])
        self.assertEqual(resultado.processadas, [])
        self.assertEqual(
            resultado.rejeicoes,
            [images.RejeicaoImagem("a.jpg", arquivos.CAMINHO_COM_LINK)],
        )

    def test_fotos_acima_do_teto_sao_rejeitadas_sem_tocar_no_disco(self):
        nomes = [f"f{i}.jpg" for i in range(6)]
        for nome in nomes:
            salvar(self.origem / nome, "JPEG")
        with (
            mock.patch.object(images, "MAX_FOTOS", 3),
            mock.patch.object(
                images, "resolver_caminho", wraps=images.resolver_caminho
            ) as resolver,
            self.assertLogs("ops_report.images", "WARNING") as logs,
        ):
            resultado = self.processar(nomes)
        self.assertEqual([p.nome for p in resultado.processadas], nomes[:3])
        self.assertEqual(
            resultado.rejeicoes,
            [
                images.RejeicaoImagem(nome, "limite de fotos por execução")
                for nome in nomes[3:]
            ],
        )
        self.assertEqual(resolver.call_count, 3)
        self.assertEqual(sorted(p.name for p in self.saida.glob("*.jpg")), nomes[:3])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("3 foto(s)", logs.output[0])

    def test_teto_padrao_de_fotos(self):
        self.assertEqual(images.MAX_FOTOS, 1000)

    def test_nome_repetido_e_processado_uma_vez(self):
        salvar(self.origem / "a.jpg", "JPEG")
        resultado = self.processar(["a.jpg", "a.jpg"])
        self.assertEqual(len(resultado.processadas), 1)
        self.assertEqual(resultado.rejeicoes, [])

    def test_nomes_que_gerariam_a_mesma_saida_nao_se_sobrescrevem(self):
        salvar(self.origem / "a.jpg", "JPEG")
        salvar(self.origem / "a.png", "PNG")
        with self.assertLogs("ops_report.images", "WARNING"):
            resultado = self.processar(["a.jpg", "a.png"])
        self.assertEqual([p.nome for p in resultado.processadas], ["a.jpg"])
        self.assertEqual(
            resultado.rejeicoes,
            [images.RejeicaoImagem("a.png", "saída já usada por outra foto")],
        )


class TesteGravacaoDasSaidas(BaseComPastas):
    """Saída de imagem com permissão restrita e sem gravar através de link."""

    def setUp(self):
        super().setUp()
        self.saida = self.raiz / "saida"
        self.fora = self.raiz / "fora.txt"
        self.fora.write_bytes(b"original")
        salvar(self.origem / "a.jpg", "JPEG")
        salvar(self.origem / "b.jpg", "JPEG")

    def processar(self, nomes=("a.jpg", "b.jpg")):
        return images.processar_imagens(self.origem, list(nomes), self.saida)

    def modo(self, caminho: Path) -> int:
        return stat.S_IMODE(caminho.lstat().st_mode)

    def processar_trocando(self, chamada: int, pasta: Path, erro=None):
        """Na chamada-ésima gravação, troca pasta por um link para outra_fora."""
        outra_fora = self.raiz / "outra_fora"
        outra_fora.mkdir()
        (outra_fora / "a.jpg").write_bytes(b"de fora")
        movida = self.raiz / "movida"
        real = images._gravar
        chamadas = []

        def trocar_e_gravar(*args, **kwargs):
            chamadas.append(True)
            if len(chamadas) == chamada:
                os.rename(pasta, movida)
                os.symlink(outra_fora, pasta)
                if erro:
                    raise erro
            return real(*args, **kwargs)

        with mock.patch.object(images, "_gravar", trocar_e_gravar):
            resultado = self.processar()
        self.assertEqual([p.name for p in outra_fora.iterdir()], ["a.jpg"])
        self.assertEqual((outra_fora / "a.jpg").read_bytes(), b"de fora")
        return resultado, movida

    def test_saida_trocada_por_link_depois_de_aberta_nao_desvia_a_gravacao(self):
        resultado, movida = self.processar_trocando(1, self.saida)
        self.assertEqual(len(resultado.processadas), 2)
        for nome in ("a.jpg", "b.jpg", "miniaturas/a.jpg", "miniaturas/b.jpg"):
            with self.subTest(nome=nome):
                self.assertTrue((movida / nome).is_file())

    def test_miniaturas_trocada_por_link_depois_de_aberta_nao_desvia(self):
        resultado, movida = self.processar_trocando(2, self.saida / "miniaturas")
        self.assertEqual(len(resultado.processadas), 2)
        self.assertEqual(sorted(p.name for p in movida.iterdir()), ["a.jpg", "b.jpg"])

    def test_falha_na_miniatura_depois_da_troca_nao_apaga_arquivo_fora(self):
        resultado, movida = self.processar_trocando(
            2, self.saida, erro=images.ImagemInvalida("falhou")
        )
        self.assertEqual([r.nome for r in resultado.rejeicoes], ["a.jpg"])
        self.assertFalse((movida / "a.jpg").exists())

    def test_jpeg_e_miniatura_saem_com_0600_e_pastas_novas_com_0750(self):
        with umask(0):
            [processada] = self.processar(["a.jpg"]).processadas
        self.assertEqual(self.modo(processada.imagem), 0o600)
        self.assertEqual(self.modo(processada.miniatura), 0o600)
        self.assertEqual(self.modo(self.saida), 0o750)
        self.assertEqual(self.modo(self.saida / "miniaturas"), 0o750)

    def conferir_link_trocado(self, destino: Path) -> None:
        (self.saida / "miniaturas").mkdir(parents=True)
        destino.symlink_to(self.fora)
        resultado = self.processar(["a.jpg"])
        self.assertEqual(resultado.rejeicoes, [])
        self.assertEqual(self.fora.read_bytes(), b"original")
        self.assertFalse(destino.is_symlink())
        with Image.open(destino) as imagem:
            self.assertEqual(imagem.format, "JPEG")

    def test_link_com_nome_do_jpeg_e_trocado_sem_escrever_no_alvo(self):
        self.conferir_link_trocado(self.saida / "a.jpg")

    def test_link_com_nome_da_miniatura_e_trocado_sem_escrever_no_alvo(self):
        self.conferir_link_trocado(self.saida / "miniaturas" / "a.jpg")

    def test_temporario_existente_recusa_a_foto_e_o_lote_segue(self):
        self.saida.mkdir()
        temporario = self.saida / "a.jpg.0badcafe.tmp"
        temporario.symlink_to(self.fora)
        sorteios = iter(["0badcafe", "1", "2", "3"])
        with (
            mock.patch(
                "ops_report.arquivos.secrets.token_hex",
                side_effect=lambda _: next(sorteios),
            ),
            self.assertLogs("ops_report.images", "WARNING"),
        ):
            resultado = self.processar()
        self.assertEqual([p.nome for p in resultado.processadas], ["b.jpg"])
        [rejeicao] = resultado.rejeicoes
        self.assertEqual(rejeicao.nome, "a.jpg")
        self.assertIn("temporário", rejeicao.motivo)
        self.assertTrue(temporario.is_symlink())
        self.assertEqual(self.fora.read_bytes(), b"original")
        self.assertFalse((self.saida / "a.jpg").exists())

    def falhar_na_miniatura(self, erro: Exception):
        gravar = images._gravar
        falhas = [erro]

        def gravar_ou_falhar(imagem, lado, pasta, nome):
            if lado == images.LADO_MINIATURA and nome == "a.jpg" and falhas:
                raise falhas.pop()
            gravar(imagem, lado, pasta, nome)

        return mock.patch.object(images, "_gravar", side_effect=gravar_ou_falhar)

    def test_falha_na_miniatura_nao_deixa_o_jpeg_e_o_lote_segue(self):
        for erro in (OSError("disco cheio"), images.ImagemInvalida("falhou")):
            with self.subTest(erro=type(erro).__name__):
                with (
                    self.falhar_na_miniatura(erro),
                    self.assertLogs("ops_report.images", "WARNING"),
                ):
                    resultado = self.processar()
                self.assertEqual([p.nome for p in resultado.processadas], ["b.jpg"])
                self.assertEqual([r.nome for r in resultado.rejeicoes], ["a.jpg"])
                self.assertFalse((self.saida / "a.jpg").exists())
                self.assertFalse((self.saida / "miniaturas" / "a.jpg").exists())
                self.assertEqual(sorted(self.saida.glob("*.tmp")), [])

    def test_foto_que_falhou_pode_ser_reprocessada(self):
        with self.falhar_na_miniatura(OSError("disco cheio")):
            with self.assertLogs("ops_report.images", "WARNING"):
                self.processar(["a.jpg"])
        [processada] = self.processar(["a.jpg"]).processadas
        self.assertTrue(processada.imagem.exists())
        self.assertTrue(processada.miniatura.exists())

    def test_saida_da_foto_que_falhou_nao_fica_registrada_como_usada(self):
        salvar(self.origem / "a.png", "PNG")
        with (
            self.falhar_na_miniatura(OSError("disco cheio")),
            self.assertLogs("ops_report.images", "WARNING"),
        ):
            resultado = self.processar(["a.jpg", "a.png"])
        self.assertEqual([p.nome for p in resultado.processadas], ["a.png"])

    def test_pasta_de_miniaturas_que_e_link_para_fora_e_recusada(self):
        outra = self.raiz / "outra"
        outra.mkdir()
        self.saida.mkdir()
        (self.saida / "miniaturas").symlink_to(outra)
        with self.assertRaisesRegex(ValueError, "miniaturas"):
            self.processar()
        self.assertEqual(list(outra.iterdir()), [])


class TesteImagensDoGerador(unittest.TestCase):
    def test_pasta_do_gerador_com_maliciosos_e_processada_ate_o_fim(self):
        with tempfile.TemporaryDirectory() as temporaria:
            raiz = Path(temporaria)
            generator.gerar(raiz / "input", maliciosos=True)
            origem = raiz / "input" / "imagens"
            cortar_ao_meio(origem / "corrompida.jpg")
            salvar(origem / "disfarcada.jpg", "PNG")
            validas = [f"comprovante_{n:03d}.jpg" for n in range(1, 21)]
            maliciosas = [e.foto_comprovante for e in generator.criar_maliciosas(1)]
            nomes = validas + maliciosas + ["corrompida.jpg", "disfarcada.jpg"]
            with self.assertLogs("ops_report.images", "WARNING"):
                resultado = images.processar_imagens(origem, nomes, raiz / "saida")
        self.assertEqual([p.nome for p in resultado.processadas], validas)
        self.assertEqual(
            [r.nome for r in resultado.rejeicoes],
            [
                "../../etc/passwd",
                generator.FOTO_GIGANTE,
                "corrompida.jpg",
                "disfarcada.jpg",
            ],
        )


if __name__ == "__main__":
    unittest.main()

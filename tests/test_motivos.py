"""Motivo de rejeição é texto constante: nada da entrada aparece nele.

Cada cenário roda com duas entradas hostis diferentes. Os motivos precisam
ser iguais nas duas e não conter nenhum marcador vindo da entrada.
"""

import io
import os
import tempfile
import unicodedata
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from PIL import Image

from ops_report import arquivos, config, generator, images, logs, validation
from tests.apoio import limite_de_tempo

HOJE = date(2026, 12, 18)
VALIDA = [
    "1",
    "2026-12-01",
    "ABC1D23",
    "Ana Souza",
    "Campinas",
    "Santos",
    "123456789",
    "10.00",
    "20.00",
    "entregue",
    "a.jpg",
]


def hostis(marca: str) -> list[str]:
    return [
        f"\u202e{marca}",
        f"{marca}\u200b\u2028\u2029",
        f'{marca}"\'"',
        f"{marca}\nsegunda linha",
        f"{marca}\r\x1b[31m",
        marca * 60,
        f"../../{marca}",
    ]


class BaseMotivos(unittest.TestCase):
    MARCAS = ("XHOSTILX", "YOUTRAY")

    def assertMotivosConstantes(self, gerar) -> None:
        a, b = (gerar(marca) for marca in self.MARCAS)
        self.assertTrue(a, "o cenário não produziu motivos")
        self.assertEqual(a, b)
        for motivo in a + b:
            for marca in self.MARCAS:
                self.assertNotIn(marca, motivo)
                self.assertNotIn(marca.lower(), motivo.lower())
            self.assertFalse(
                any(
                    unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in motivo
                ),
                repr(motivo),
            )
            self.assertLessEqual(len(motivo), 80, motivo)

    def pasta(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory()))


class TesteMotivosDaValidacao(BaseMotivos):
    def test_campo_hostil_em_cada_coluna(self):
        def gerar(marca: str) -> list[str]:
            motivos = []
            for indice in range(len(VALIDA)):
                for valor in hostis(marca):
                    campos = list(VALIDA)
                    campos[indice] = valor
                    _, rejeicoes = validation.validar_linha(2, campos, HOJE, set())
                    motivos += [r.motivo for r in rejeicoes]
            return motivos

        self.assertMotivosConstantes(gerar)

    def test_quantidade_de_colunas_errada(self):
        def gerar(marca: str) -> list[str]:
            quantidade = 2 if marca == self.MARCAS[0] else 17
            campos = [marca] * quantidade
            _, rejeicoes = validation.validar_linha(2, campos, HOJE, set())
            return [r.motivo for r in rejeicoes]

        self.assertMotivosConstantes(gerar)

    def test_linha_malformada_no_csv(self):
        def gerar(marca: str) -> list[str]:
            caminho = self.pasta() / "entregas.csv"
            linhas = [
                ",".join(validation.COLUNAS),
                f'1,"{marca}"x,{marca}',
                f'2,"{marca}\x00"',
            ]
            caminho.write_text("\n".join(linhas) + "\n", encoding="utf-8")
            with self.assertLogs("ops_report.validation", "WARNING"):
                resultado = validation.validar_csv(caminho, HOJE)
            return [r.motivo for r in resultado.rejeicoes] + [
                f.motivo for f in resultado.falhas
            ]

        self.assertMotivosConstantes(gerar)

    def test_arquivo_acima_do_limite(self):
        def gerar(marca: str) -> list[str]:
            caminho = self.pasta() / "entregas.csv"
            tamanho = 30 if marca == self.MARCAS[0] else 300
            caminho.write_bytes(b"x" * tamanho)
            with (
                mock.patch.object(validation, "MAX_BYTES_CSV", 20),
                self.assertRaises(validation.ArquivoInvalido) as contexto,
            ):
                validation.validar_csv(caminho, HOJE)
            return [str(contexto.exception)]

        self.assertMotivosConstantes(gerar)


class TesteMotivosDoLog(BaseMotivos):
    def test_falha_do_arquivo_de_log(self):
        def gerar(marca: str) -> list[str]:
            pasta = self.pasta()
            grande = pasta / "grande.log"
            tamanho = 30 if marca == self.MARCAS[0] else 300
            grande.write_bytes(marca.encode() * tamanho)
            fifo = pasta / "fifo.log"
            os.mkfifo(fifo, 0o600)
            motivos = []
            with (
                mock.patch.object(logs, "MAX_BYTES_LOG", 20),
                self.assertLogs("ops_report.logs", "ERROR"),
                limite_de_tempo(5),
            ):
                for caminho in (grande, fifo, pasta / f"{marca}.log"):
                    motivos.append(logs.analisar_log(caminho)["falha"])
            return motivos

        self.assertMotivosConstantes(gerar)


class TesteMotivosDeCaminhoComLink(BaseMotivos):
    """Link no caminho vira sempre a mesma mensagem, sem o nome do link."""

    def links(self, marca: str) -> list[Path]:
        raiz = self.pasta()
        alvo = raiz / "alvo"
        alvo.mkdir(mode=0o700)
        (alvo / "a.txt").write_bytes(b"x")
        (alvo / ".env").write_bytes(b"SMTP_HOST=localhost\n")
        os.chmod(alvo / ".env", 0o600)
        criados = []
        for nome in hostis(marca):
            if "/" in nome or len(nome.encode()) > 200:
                continue
            link = raiz / nome
            link.symlink_to(alvo)
            criados.append(link)
        return criados

    def test_mensagem_constante_em_cada_ponto_que_le_ou_grava(self):
        def gerar(marca: str) -> list[str]:
            mensagens = []
            for link in self.links(marca):
                chamadas = (
                    lambda: arquivos.abrir_pasta(link).__enter__(),
                    lambda: arquivos.ler_arquivo_comum(link / "a.txt", 10),
                    lambda: arquivos.abrir_arquivo_comum(
                        link / "a.txt", 10, errors="strict"
                    ),
                    lambda: validation.validar_csv(link / "a.txt", HOJE),
                    lambda: config.carregar_smtp(link / ".env"),
                    lambda: generator.gerar(link / "input"),
                )
                for chamada in chamadas:
                    with self.assertRaises(Exception) as contexto:
                        chamada()
                    mensagens.append(str(contexto.exception))
                with self.assertLogs("ops_report.logs", "ERROR"):
                    mensagens.append(logs.analisar_log(link / "a.txt")["falha"])
            return mensagens

        self.assertMotivosConstantes(gerar)

    def test_texto_da_mensagem(self):
        self.assertEqual(
            arquivos.CAMINHO_COM_LINK,
            "caminho com link simbólico ou com parte que não é pasta",
        )
        with self.assertRaises(arquivos.ArquivoRecusado) as contexto:
            with arquivos.abrir_pasta(self.links("XHOSTILX")[0]):
                pass
        self.assertEqual(contexto.exception.args, (arquivos.CAMINHO_COM_LINK,))


def png(tamanho: tuple[int, int]) -> bytes:
    saida = io.BytesIO()
    Image.new("RGB", tamanho, "white").save(saida, "PNG")
    return saida.getvalue()


def jpeg(tamanho: tuple[int, int]) -> bytes:
    saida = io.BytesIO()
    Image.new("RGB", tamanho, "white").save(saida, "JPEG")
    return saida.getvalue()


class TesteMotivosDasImagens(BaseMotivos):
    def processar(self, arquivos: dict[str, bytes], nomes: list[str]) -> list[str]:
        raiz = self.pasta()
        origem = raiz / "origem"
        origem.mkdir()
        for nome, conteudo in arquivos.items():
            (origem / nome).write_bytes(conteudo)
        with self.assertLogs("ops_report.images", "WARNING"):
            resultado = images.processar_imagens(origem, nomes, raiz / "saida")
        return [r.motivo for r in resultado.rejeicoes]

    def test_nome_hostil(self):
        self.assertMotivosConstantes(
            lambda marca: self.processar({}, [v + ".jpg" for v in hostis(marca)])
        )

    def test_extensao_que_nao_confere(self):
        def gerar(marca: str) -> list[str]:
            if marca == self.MARCAS[0]:
                arquivos = {f"{marca}.jpg": png((10, 10))}
            else:
                arquivos = {f"{marca}.png": jpeg((12, 30))}
            return self.processar(arquivos, list(arquivos))

        self.assertMotivosConstantes(gerar)

    def test_saida_ja_usada(self):
        def gerar(marca: str) -> list[str]:
            arquivos = {f"{marca}.jpg": jpeg((10, 10)), f"{marca}.png": png((10, 10))}
            return self.processar(arquivos, list(arquivos))

        self.assertMotivosConstantes(gerar)

    def test_acima_do_limite_de_pixels(self):
        def gerar(marca: str) -> list[str]:
            lado = (20, 20) if marca == self.MARCAS[0] else (31, 47)
            with mock.patch.object(images, "MAX_PIXELS", 100):
                return self.processar({f"{marca}.png": png(lado)}, [f"{marca}.png"])

        self.assertMotivosConstantes(gerar)

    def test_acima_do_limite_de_bytes(self):
        def gerar(marca: str) -> list[str]:
            conteudo = png((10, 10) if marca == self.MARCAS[0] else (90, 70))
            with mock.patch.object(images, "MAX_BYTES_IMAGEM", 40):
                return self.processar({f"{marca}.png": conteudo}, [f"{marca}.png"])

        self.assertMotivosConstantes(gerar)

    def test_temporario_ja_existente(self):
        def gerar(marca: str) -> list[str]:
            raiz = self.pasta()
            origem, saida = raiz / "origem", raiz / "saida"
            origem.mkdir()
            saida.mkdir()
            (origem / f"{marca}.jpg").write_bytes(jpeg((10, 10)))
            (saida / f"{marca}.jpg.0badcafe.tmp").write_bytes(b"")
            with (
                mock.patch(
                    "ops_report.arquivos.secrets.token_hex", return_value="0badcafe"
                ),
                self.assertLogs("ops_report.images", "WARNING"),
            ):
                resultado = images.processar_imagens(origem, [f"{marca}.jpg"], saida)
            return [r.motivo for r in resultado.rejeicoes]

        self.assertMotivosConstantes(gerar)


if __name__ == "__main__":
    unittest.main()

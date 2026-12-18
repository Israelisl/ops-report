import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ops_report import arquivos
from tests.apoio import limite_de_tempo, stat_falso, umask


def modo(caminho: Path) -> int:
    return stat.S_IMODE(caminho.lstat().st_mode)


class TesteGravacaoAtomica(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.destino = self.raiz / "saida.bin"
        self.temporario = self.raiz / "saida.bin.tmp"
        self.sorteado = self.raiz / "saida.bin.0badcafe.tmp"
        self.fora = self.raiz / "fora.txt"
        self.fora.write_bytes(b"original")

    def gravar(self, conteudo: bytes = b"novo") -> None:
        with arquivos.gravacao_atomica(self.destino) as arquivo:
            arquivo.write(conteudo)

    def test_grava_com_modo_0600_mesmo_com_umask_zero(self):
        with umask(0):
            self.gravar()
        self.assertEqual(self.destino.read_bytes(), b"novo")
        self.assertEqual(modo(self.destino), 0o600)
        self.assertEqual(self.temporarios(), [])

    def temporarios(self) -> list[Path]:
        return sorted(self.raiz.glob("saida.bin.*.tmp"))

    def sorteio_fixo(self):
        return mock.patch.object(arquivos.secrets, "token_hex", return_value="0badcafe")

    def test_dois_temporarios_do_mesmo_destino_nao_colidem(self):
        with arquivos.gravacao_atomica(self.destino) as primeiro:
            with arquivos.gravacao_atomica(self.destino) as segundo:
                self.assertEqual(len(set(self.temporarios())), 2)
                segundo.write(b"segundo")
            primeiro.write(b"primeiro")
        self.assertEqual(self.destino.read_bytes(), b"primeiro")
        self.assertEqual(self.temporarios(), [])

    def test_temporario_antigo_nao_impede_nova_gravacao_nem_e_apagado(self):
        self.temporario.write_bytes(b"processo morto")
        self.sorteado.write_bytes(b"processo morto")
        self.gravar()
        self.assertEqual(self.destino.read_bytes(), b"novo")
        self.assertEqual(self.temporario.read_bytes(), b"processo morto")
        self.assertEqual(self.sorteado.read_bytes(), b"processo morto")

    def test_arquivo_com_o_nome_sorteado_e_recusado_sem_ser_tocado(self):
        self.sorteado.write_bytes(b"de outra pessoa")
        with self.sorteio_fixo(), self.assertRaises(FileExistsError):
            self.gravar()
        self.assertEqual(self.sorteado.read_bytes(), b"de outra pessoa")
        self.assertFalse(self.destino.exists())

    def test_link_com_o_nome_sorteado_e_recusado_sem_escrever_no_alvo(self):
        self.sorteado.symlink_to(self.fora)
        with self.sorteio_fixo(), self.assertRaises(FileExistsError):
            self.gravar()
        self.assertTrue(self.sorteado.is_symlink())
        self.assertEqual(self.fora.read_bytes(), b"original")

    def test_destino_que_e_link_e_trocado_sem_escrever_no_alvo(self):
        self.destino.symlink_to(self.fora)
        self.gravar()
        self.assertFalse(self.destino.is_symlink())
        self.assertEqual(self.destino.read_bytes(), b"novo")
        self.assertEqual(self.fora.read_bytes(), b"original")

    def test_erro_na_escrita_apaga_o_temporario_e_preserva_o_destino(self):
        self.destino.write_bytes(b"anterior")
        with self.assertRaises(RuntimeError):
            with arquivos.gravacao_atomica(self.destino) as arquivo:
                arquivo.write(b"metade")
                raise RuntimeError("falhou no meio")
        self.assertEqual(self.temporarios(), [])
        self.assertEqual(self.destino.read_bytes(), b"anterior")

    def test_erro_nao_apaga_temporario_que_outro_processo_pos_no_lugar(self):
        with self.assertRaises(RuntimeError):
            with arquivos.gravacao_atomica(self.destino):
                [temporario] = self.temporarios()
                os.unlink(temporario)
                temporario.write_bytes(b"de outra pessoa")
                raise RuntimeError("falhou")
        self.assertEqual(temporario.read_bytes(), b"de outra pessoa")


class TesteCriarPastas(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)

    def test_cria_a_pasta_e_as_ancestrais_em_0750(self):
        with umask(0):
            arquivos.criar_pastas(self.raiz / "a" / "b" / "c")
        for parte in ("a", "a/b", "a/b/c"):
            with self.subTest(parte=parte):
                modo = stat.S_IMODE((self.raiz / parte).stat().st_mode)
                self.assertEqual(modo, 0o750)

    def test_pasta_existente_mantem_o_modo(self):
        pasta = self.raiz / "a"
        pasta.mkdir(mode=0o700)
        arquivos.criar_pastas(pasta / "b")
        self.assertEqual(stat.S_IMODE(pasta.stat().st_mode), 0o700)


class TesteLerArquivoComum(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.caminho = self.raiz / "dados.bin"
        self.caminho.write_bytes(b"conteudo")
        os.chmod(self.caminho, 0o600)

    def ler(self, caminho: Path | None = None, maximo: int = 100, **opcoes) -> bytes:
        with limite_de_tempo(5):
            return arquivos.ler_arquivo_comum(caminho or self.caminho, maximo, **opcoes)

    def recusa(self, motivo: str, caminho: Path | None = None, **opcoes) -> None:
        with self.assertRaisesRegex(arquivos.ArquivoRecusado, motivo):
            self.ler(caminho, **opcoes)

    def test_le_arquivo_comum(self):
        self.assertEqual(self.ler(), b"conteudo")
        self.assertEqual(self.ler(privado=True), b"conteudo")

    def test_fifo_e_recusada_sem_bloquear(self):
        fifo = self.raiz / "fifo"
        os.mkfifo(fifo, 0o600)
        self.recusa("não é um arquivo comum", fifo)

    def test_fifo_trocada_depois_do_stat_e_recusada_sem_bloquear(self):
        fifo = self.raiz / "fifo"
        os.mkfifo(fifo, 0o600)
        comum = os.lstat(self.caminho)
        with mock.patch.object(arquivos.os, "lstat", return_value=comum):
            self.recusa("não é um arquivo comum", fifo)

    def test_dispositivo_e_recusado(self):
        self.recusa("não é um arquivo comum", Path("/dev/zero"))

    def test_link_para_fora_e_recusado(self):
        fora = self.raiz / "fora"
        fora.mkdir()
        alvo = fora / "segredo.bin"
        alvo.write_bytes(b"segredo")
        os.chmod(alvo, 0o600)
        link = self.raiz / "link.bin"
        link.symlink_to(alvo)
        for opcoes in ({}, {"privado": True}):
            with self.subTest(**opcoes):
                self.recusa("não é um arquivo comum", link, **opcoes)

    def test_link_trocado_depois_do_stat_e_recusado(self):
        link = self.raiz / "link.bin"
        link.symlink_to(self.caminho)
        comum = os.lstat(self.caminho)
        with (
            mock.patch.object(arquivos.os, "lstat", return_value=comum),
            self.assertRaises(OSError),
        ):
            self.ler(link)

    def test_permissao_aberta_e_recusada_no_modo_privado(self):
        for permissao in (0o644, 0o640, 0o604, 0o620, 0o602, 0o601, 0o610):
            with self.subTest(permissao=oct(permissao)):
                os.chmod(self.caminho, permissao)
                self.recusa(f"{permissao:04o}", privado=True)
                self.assertEqual(self.ler(), b"conteudo")

    def test_0400_e_aceito_no_modo_privado(self):
        os.chmod(self.caminho, 0o400)
        self.assertEqual(self.ler(privado=True), b"conteudo")

    def test_outro_dono_e_recusado_no_modo_privado(self):
        real = os.fstat

        def fstat_de_outro_dono(descritor):
            campos = list(real(descritor))
            campos[4] = os.getuid() + 1
            return os.stat_result(campos)

        with mock.patch.object(arquivos.os, "fstat", side_effect=fstat_de_outro_dono):
            self.recusa("outro usuário", privado=True)
            self.assertEqual(self.ler(), b"conteudo")

    def test_arquivo_acima_do_teto_e_recusado(self):
        self.recusa("acima de 4", maximo=4)

    def test_arquivo_que_cresce_durante_a_leitura_e_recusado(self):
        self.caminho.write_bytes(b"x" * 50)
        pequeno = stat_falso(self.caminho, 10)
        with (
            mock.patch.object(arquivos.os, "lstat", return_value=pequeno),
            mock.patch.object(arquivos.os, "fstat", return_value=pequeno),
        ):
            self.recusa("durante a leitura", maximo=20)


class TesteAbrirArquivoComum(unittest.TestCase):
    """O leitor de texto (CSV e log) também não segue link simbólico."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.alvo = self.raiz / "segredo.txt"
        self.alvo.write_text("chave privada\n", encoding="utf-8")
        self.link = self.raiz / "entregas.csv"
        self.link.symlink_to(self.alvo)

    def abrir(self, caminho: Path):
        with limite_de_tempo(5):
            return arquivos.abrir_arquivo_comum(caminho, 100, errors="strict")

    def test_le_arquivo_comum(self):
        with self.abrir(self.alvo) as arquivo:
            self.assertEqual(arquivo.read(), "chave privada\n")

    def test_link_e_recusado_sem_ler_o_alvo(self):
        with self.assertRaisesRegex(arquivos.ArquivoRecusado, "não é um arquivo comum"):
            self.abrir(self.link)

    def test_link_trocado_depois_do_stat_e_recusado(self):
        comum = os.lstat(self.alvo)
        with (
            mock.patch.object(arquivos.os, "lstat", return_value=comum),
            self.assertRaises(OSError),
        ):
            self.abrir(self.link)


if __name__ == "__main__":
    unittest.main()

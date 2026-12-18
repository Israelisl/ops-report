import os
import stat
import tempfile
import unittest
from pathlib import Path

from ops_report import arquivos
from tests.apoio import umask


def modo(caminho: Path) -> int:
    return stat.S_IMODE(caminho.lstat().st_mode)


class TesteGravacaoAtomica(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.destino = self.raiz / "saida.bin"
        self.temporario = self.raiz / "saida.bin.tmp"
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
        self.assertFalse(self.temporario.exists())

    def test_temporario_existente_e_recusado_sem_ser_tocado(self):
        self.temporario.write_bytes(b"de outra pessoa")
        with self.assertRaises(FileExistsError):
            self.gravar()
        self.assertEqual(self.temporario.read_bytes(), b"de outra pessoa")
        self.assertFalse(self.destino.exists())

    def test_temporario_que_e_link_e_recusado_sem_escrever_no_alvo(self):
        self.temporario.symlink_to(self.fora)
        with self.assertRaises(FileExistsError):
            self.gravar()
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
        self.assertFalse(self.temporario.exists())
        self.assertEqual(self.destino.read_bytes(), b"anterior")

    def test_erro_nao_apaga_temporario_que_outro_processo_pos_no_lugar(self):
        with self.assertRaises(RuntimeError):
            with arquivos.gravacao_atomica(self.destino):
                os.unlink(self.temporario)
                self.temporario.write_bytes(b"de outra pessoa")
                raise RuntimeError("falhou")
        self.assertEqual(self.temporario.read_bytes(), b"de outra pessoa")


if __name__ == "__main__":
    unittest.main()

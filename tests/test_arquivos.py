import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()

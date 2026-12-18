import contextlib
import os
import shutil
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

    @contextlib.contextmanager
    def gravacao(self):
        with (
            arquivos.abrir_pasta(self.raiz) as pasta,
            arquivos.gravacao_atomica(pasta, self.destino.name) as arquivo,
        ):
            yield arquivo

    def gravar(self, conteudo: bytes = b"novo") -> None:
        with self.gravacao() as arquivo:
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
        with self.gravacao() as primeiro:
            with self.gravacao() as segundo:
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
            with self.gravacao() as arquivo:
                arquivo.write(b"metade")
                raise RuntimeError("falhou no meio")
        self.assertEqual(self.temporarios(), [])
        self.assertEqual(self.destino.read_bytes(), b"anterior")

    def test_erro_nao_apaga_temporario_que_outro_processo_pos_no_lugar(self):
        with self.assertRaises(RuntimeError):
            with self.gravacao():
                [temporario] = self.temporarios()
                os.unlink(temporario)
                temporario.write_bytes(b"de outra pessoa")
                raise RuntimeError("falhou")
        self.assertEqual(temporario.read_bytes(), b"de outra pessoa")


class TesteGravacaoPeloDescritor(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.pasta = self.raiz / "dados"
        self.pasta.mkdir()
        self.movida = self.raiz / "movida"
        self.fora = self.raiz / "fora"
        self.fora.mkdir()

    def trocar_por_link(self):
        os.rename(self.pasta, self.movida)
        os.symlink(self.fora, self.pasta)

    def test_nome_invalido_e_recusado_sem_criar_nada(self):
        with arquivos.abrir_pasta(self.pasta) as pasta:
            for nome in ("", ".", "..", "a/b", "../x", "x\0y"):
                with self.subTest(nome=nome), self.assertRaises(ValueError):
                    with arquivos.gravacao_atomica(pasta, nome):
                        pass
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_pasta_trocada_por_link_antes_de_gravar_nao_desvia_a_gravacao(self):
        with arquivos.abrir_pasta(self.pasta) as pasta:
            self.trocar_por_link()
            with arquivos.gravacao_atomica(pasta, "a.bin") as arquivo:
                arquivo.write(b"novo")
        self.assertEqual((self.movida / "a.bin").read_bytes(), b"novo")
        self.assertEqual(list(self.fora.iterdir()), [])

    def test_pasta_trocada_entre_o_temporario_e_o_replace_nao_desvia(self):
        with arquivos.abrir_pasta(self.pasta) as pasta:
            with arquivos.gravacao_atomica(pasta, "a.bin") as arquivo:
                arquivo.write(b"novo")
                self.trocar_por_link()
        self.assertEqual([p.name for p in self.movida.iterdir()], ["a.bin"])
        self.assertEqual(list(self.fora.iterdir()), [])

    def test_erro_depois_da_troca_apaga_o_temporario_na_pasta_original(self):
        with self.assertRaises(RuntimeError):
            with arquivos.abrir_pasta(self.pasta) as pasta:
                with arquivos.gravacao_atomica(pasta, "a.bin"):
                    self.trocar_por_link()
                    raise RuntimeError("falhou")
        self.assertEqual(list(self.movida.iterdir()), [])
        self.assertEqual(list(self.fora.iterdir()), [])


class TesteAbrirPasta(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.fora = self.raiz / "fora"
        self.fora.mkdir()

    def assertPasta(self, descritor: int, caminho: Path) -> None:
        info, esperado = os.fstat(descritor), caminho.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        self.assertEqual((info.st_dev, info.st_ino), (esperado.st_dev, esperado.st_ino))

    def test_abre_pasta_existente(self):
        with arquivos.abrir_pasta(self.fora) as pasta:
            self.assertPasta(pasta, self.fora)

    def test_caminho_relativo_parte_da_pasta_atual(self):
        atual = os.getcwd()
        self.addCleanup(os.chdir, atual)
        os.chdir(self.raiz)
        with arquivos.abrir_pasta(Path("fora")) as pasta:
            self.assertPasta(pasta, self.fora)

    def test_cria_a_pasta_e_as_ancestrais_em_0750(self):
        destino = self.raiz / "a" / "b" / "c"
        with umask(0), arquivos.abrir_pasta(destino, criar=True) as pasta:
            self.assertPasta(pasta, destino)
        for parte in ("a", "a/b", "a/b/c"):
            with self.subTest(parte=parte):
                self.assertEqual(modo(self.raiz / parte), 0o750)

    def test_cria_com_o_modo_pedido(self):
        destino = self.raiz / "a" / "b"
        with umask(0), arquivos.abrir_pasta(destino, criar=True, modo=0o700):
            pass
        self.assertEqual(modo(self.raiz / "a"), 0o700)
        self.assertEqual(modo(destino), 0o700)
        self.assertEqual(arquivos.MODO_DATA, 0o700)

    def test_pasta_existente_mantem_o_modo(self):
        (self.raiz / "a").mkdir(mode=0o700)
        with arquivos.abrir_pasta(self.raiz / "a" / "b", criar=True):
            pass
        self.assertEqual(modo(self.raiz / "a"), 0o700)

    def test_inexistente_sem_criar_levanta_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            with arquivos.abrir_pasta(self.raiz / "nao" / "existe"):
                pass
        self.assertFalse((self.raiz / "nao").exists())

    def test_link_em_qualquer_parte_e_recusado_sem_criar_nada_no_alvo(self):
        (self.raiz / "link").symlink_to(self.fora)
        for caminho in (self.raiz / "link", self.raiz / "link" / "nova"):
            for criar in (False, True):
                with self.subTest(caminho=caminho.name, criar=criar):
                    with self.assertRaises(arquivos.ArquivoRecusado) as erro:
                        with arquivos.abrir_pasta(caminho, criar=criar):
                            pass
                    self.assertEqual(erro.exception.motivo, arquivos.CAMINHO_COM_LINK)
        self.assertEqual(list(self.fora.iterdir()), [])

    def test_arquivo_no_lugar_da_pasta_e_recusado(self):
        (self.raiz / "arquivo").write_bytes(b"x")
        for caminho in (self.raiz / "arquivo", self.raiz / "arquivo" / "sub"):
            with self.subTest(caminho=caminho.name):
                with self.assertRaises(arquivos.ArquivoRecusado):
                    with arquivos.abrir_pasta(caminho, criar=True):
                        pass

    def test_subpasta_relativa_a_um_descritor(self):
        with (
            arquivos.abrir_pasta(self.raiz) as raiz,
            umask(0),
            arquivos.abrir_pasta(Path("x/y"), criar=True, dentro=raiz) as pasta,
        ):
            self.assertPasta(pasta, self.raiz / "x" / "y")
        self.assertEqual(modo(self.raiz / "x"), 0o750)

    def test_subpasta_com_ponto_ponto_ou_absoluta_e_recusada(self):
        with arquivos.abrir_pasta(self.raiz) as raiz:
            for nome in ("..", "x/../..", "/etc", ""):
                with self.subTest(nome=nome), self.assertRaises(ValueError):
                    with arquivos.abrir_pasta(Path(nome), dentro=raiz):
                        pass

    def test_descritor_fica_na_pasta_original_mesmo_se_ela_for_trocada(self):
        original = self.raiz / "dados"
        original.mkdir()
        with arquivos.abrir_pasta(original) as pasta:
            original.rename(self.raiz / "movida")
            original.symlink_to(self.fora)
            os.close(os.open("novo", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=pasta))
        self.assertTrue((self.raiz / "movida" / "novo").exists())
        self.assertEqual(list(self.fora.iterdir()), [])

    def test_descritor_e_fechado_na_saida(self):
        with arquivos.abrir_pasta(self.fora) as pasta:
            pass
        with self.assertRaises(OSError):
            os.fstat(pasta)


class TesteAbrirPastaConferida(unittest.TestCase):
    """privada: data/ do próprio usuário, sem nada para grupo ou outros.

    propria: subpasta do próprio usuário, sem escrita para grupo ou outros.
    """

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.data = self.raiz / "data"

    def abrir(self, caminho: Path, **opcoes) -> None:
        with arquivos.abrir_pasta(caminho, **opcoes):
            pass

    def test_privada_aberta_e_recusada_sem_mudar_o_modo(self):
        for permissao in (0o750, 0o705, 0o755):
            with self.subTest(permissao=oct(permissao)):
                self.data.mkdir(exist_ok=True)
                self.data.chmod(permissao)
                with self.assertRaises(arquivos.ArquivoRecusado) as erro:
                    self.abrir(self.data, criar=True, privada=True)
                self.assertEqual(erro.exception.motivo, arquivos.PERMISSAO_ABERTA)
                self.assertEqual(str(erro.exception), arquivos.PASTA_ABERTA)
                self.assertIn("chmod 700 data", str(erro.exception))
                self.assertEqual(modo(self.data), permissao)

    def test_privada_em_0700_e_aceita_e_a_criada_tambem(self):
        self.data.mkdir(mode=0o700)
        self.abrir(self.data, privada=True)
        nova = self.raiz / "nova"
        with umask(0):
            self.abrir(nova, criar=True, modo=arquivos.MODO_DATA, privada=True)
        self.assertEqual(modo(nova), 0o700)

    def test_dono_diferente_do_usuario_efetivo_e_recusado(self):
        self.data.mkdir(mode=0o700)
        for opcoes in ({"privada": True}, {"propria": True}):
            with (
                self.subTest(opcoes=opcoes),
                mock.patch.object(
                    arquivos.os, "geteuid", return_value=os.geteuid() + 1
                ),
                self.assertRaises(arquivos.ArquivoRecusado) as erro,
            ):
                self.abrir(self.data, **opcoes)
            self.assertEqual(erro.exception.motivo, arquivos.OUTRO_DONO)

    def test_propria_com_escrita_para_grupo_ou_outros_e_recusada(self):
        pasta = self.raiz / "logs"
        for permissao in (0o770, 0o702, 0o777):
            with self.subTest(permissao=oct(permissao)):
                pasta.mkdir(exist_ok=True)
                pasta.chmod(permissao)
                with self.assertRaises(arquivos.ArquivoRecusado) as erro:
                    self.abrir(pasta, propria=True)
                self.assertEqual(erro.exception.motivo, arquivos.PERMISSAO_ABERTA)
                self.assertEqual(str(erro.exception), arquivos.PASTA_COM_ESCRITA)

    def test_propria_em_0750_e_aceita(self):
        pasta = self.raiz / "logs"
        pasta.mkdir(mode=0o750)
        pasta.chmod(0o750)
        self.abrir(pasta, propria=True)

    def test_partes_intermediarias_nao_sao_conferidas(self):
        aberta = self.raiz / "aberta"
        aberta.mkdir()
        aberta.chmod(0o777)
        self.addCleanup(aberta.chmod, 0o700)
        final = aberta / "data"
        final.mkdir(mode=0o700)
        self.abrir(final, privada=True)

    def test_sem_opcao_nada_e_conferido(self):
        self.data.mkdir()
        self.data.chmod(0o777)
        self.addCleanup(self.data.chmod, 0o700)
        self.abrir(self.data)


class TesteTrocarPasta(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.nova = self.raiz / "nova"
        self.nova.mkdir(mode=0o700)
        (self.nova / "n.txt").write_bytes(b"nova")
        self.fd = os.open(self.raiz, arquivos.FLAGS_PASTA)
        self.addCleanup(os.close, self.fd)

    def trocar(self, nova="nova", destino="destino", antiga="antiga") -> bool:
        return arquivos.trocar_pasta(self.fd, nova, destino, antiga)

    def test_a_atual_sai_para_antiga_e_a_nova_entra_em_0750(self):
        (self.raiz / "destino").mkdir()
        (self.raiz / "destino" / "v.txt").write_bytes(b"velha")
        with umask(0):
            self.assertTrue(self.trocar())
        self.assertEqual((self.raiz / "destino" / "n.txt").read_bytes(), b"nova")
        self.assertEqual((self.raiz / "antiga" / "v.txt").read_bytes(), b"velha")
        self.assertFalse(self.nova.exists())
        self.assertEqual(modo(self.raiz / "destino"), 0o750)

    def test_sem_pasta_atual_a_nova_so_entra(self):
        self.assertFalse(self.trocar())
        self.assertEqual((self.raiz / "destino" / "n.txt").read_bytes(), b"nova")
        self.assertFalse((self.raiz / "antiga").exists())

    def test_se_a_nova_nao_entra_a_atual_volta_para_o_lugar(self):
        (self.raiz / "destino").mkdir()
        (self.raiz / "destino" / "v.txt").write_bytes(b"velha")
        real = os.rename
        chamadas = []

        def falhar_na_segunda(*args, **kwargs):
            chamadas.append(args)
            if len(chamadas) == 2:
                raise OSError(28, "No space left on device")
            return real(*args, **kwargs)

        with mock.patch.object(arquivos.os, "rename", falhar_na_segunda):
            with self.assertRaises(OSError):
                self.trocar()
        self.assertEqual(len(chamadas), 3)
        self.assertEqual((self.raiz / "destino" / "v.txt").read_bytes(), b"velha")
        self.assertFalse((self.raiz / "antiga").exists())
        self.assertTrue((self.nova / "n.txt").exists())

    def test_nova_que_e_link_e_recusada_sem_mexer_em_nada(self):
        fora = self.raiz / "fora"
        fora.mkdir(mode=0o700)
        (self.raiz / "link").symlink_to(fora)
        (self.raiz / "destino").mkdir()
        with self.assertRaises(arquivos.ArquivoRecusado) as erro:
            self.trocar(nova="link")
        self.assertEqual(erro.exception.motivo, arquivos.CAMINHO_COM_LINK)
        self.assertEqual(modo(fora), 0o700)
        self.assertTrue((self.raiz / "link").is_symlink())
        self.assertTrue((self.raiz / "destino").is_dir())
        self.assertFalse((self.raiz / "antiga").exists())

    def test_nomes_invalidos_sao_recusados_sem_mexer_em_nada(self):
        for campo in ("nova", "destino", "antiga"):
            for nome in ("", ".", "..", "a/b"):
                with self.subTest(campo=campo, nome=nome):
                    with self.assertRaises(ValueError):
                        self.trocar(**{campo: nome})
        self.assertTrue((self.nova / "n.txt").exists())

    def test_pasta_trocada_por_link_depois_de_aberta_nao_desvia_a_troca(self):
        fora = Path(tempfile.mkdtemp(dir=self.raiz.parent))
        self.addCleanup(os.rmdir, fora)
        movida = self.raiz.with_name(self.raiz.name + "-movida")
        self.raiz.rename(movida)
        self.addCleanup(movida.rename, self.raiz)
        self.raiz.symlink_to(fora)
        self.addCleanup(self.raiz.unlink)
        self.trocar()
        self.assertTrue((movida / "destino" / "n.txt").exists())
        self.assertEqual(list(fora.iterdir()), [])


class TesteRemoverPasta(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.fora = self.raiz / "fora"
        self.fora.mkdir()
        (self.fora / "f.txt").write_bytes(b"fora")
        self.fd = os.open(self.raiz, arquivos.FLAGS_PASTA)
        self.addCleanup(os.close, self.fd)

    def test_rmtree_desta_plataforma_resiste_a_troca_por_link(self):
        self.assertTrue(shutil.rmtree.avoids_symlink_attacks)

    def test_remove_a_arvore_e_apaga_links_sem_seguir(self):
        alvo = self.raiz / "velha" / "sub"
        alvo.mkdir(parents=True)
        (alvo / "a.txt").write_bytes(b"x")
        (alvo / "link_pasta").symlink_to(self.fora)
        (alvo / "link_arquivo").symlink_to(self.fora / "f.txt")
        arquivos.remover_pasta(self.fd, "velha")
        self.assertFalse((self.raiz / "velha").exists())
        self.assertEqual((self.fora / "f.txt").read_bytes(), b"fora")

    def test_nome_que_e_link_e_recusado_sem_tocar_no_alvo(self):
        (self.raiz / "link").symlink_to(self.fora)
        with self.assertRaises(arquivos.ArquivoRecusado) as erro:
            arquivos.remover_pasta(self.fd, "link")
        self.assertEqual(erro.exception.motivo, arquivos.CAMINHO_COM_LINK)
        self.assertTrue((self.raiz / "link").is_symlink())
        self.assertEqual((self.fora / "f.txt").read_bytes(), b"fora")

    def test_inexistente_levanta_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            arquivos.remover_pasta(self.fd, "nao_existe")

    def test_nomes_invalidos_sao_recusados(self):
        for nome in ("", ".", "..", "fora/f.txt"):
            with self.subTest(nome=nome), self.assertRaises(ValueError):
                arquivos.remover_pasta(self.fd, nome)
        self.assertTrue((self.fora / "f.txt").exists())

    def test_pasta_trocada_por_link_depois_de_aberta_nao_desvia_a_remocao(self):
        (self.raiz / "velha").mkdir()
        externo = Path(tempfile.mkdtemp(dir=self.raiz.parent))
        self.addCleanup(shutil.rmtree, externo)
        (externo / "velha").mkdir()
        (externo / "velha" / "e.txt").write_bytes(b"externo")
        movida = self.raiz.with_name(self.raiz.name + "-movida")
        self.raiz.rename(movida)
        self.addCleanup(movida.rename, self.raiz)
        self.raiz.symlink_to(externo)
        self.addCleanup(self.raiz.unlink)
        arquivos.remover_pasta(self.fd, "velha")
        self.assertFalse((movida / "velha").exists())
        self.assertEqual((externo / "velha" / "e.txt").read_bytes(), b"externo")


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


class TesteLeituraRelativaAPasta(unittest.TestCase):
    """Os dois leitores abrem a pasta sem seguir link e leem pelo descritor."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.pasta = self.raiz / "dados"
        self.pasta.mkdir()
        (self.pasta / "a.txt").write_text("original\n", encoding="utf-8")
        self.fora = self.raiz / "fora"
        self.fora.mkdir()
        (self.fora / "a.txt").write_text("de fora\n", encoding="utf-8")

    def ler(self, leitor: str, caminho: Path) -> str:
        if leitor == "binario":
            return arquivos.ler_arquivo_comum(caminho, 100).decode()
        with arquivos.abrir_arquivo_comum(caminho, 100, errors="strict") as arquivo:
            return arquivo.read()

    def test_link_numa_pasta_ancestral_e_recusado_sem_ler_o_alvo(self):
        (self.raiz / "link").symlink_to(self.fora)
        for leitor in ("binario", "texto"):
            with self.subTest(leitor=leitor):
                with self.assertRaises(arquivos.ArquivoRecusado) as erro:
                    self.ler(leitor, self.raiz / "link" / "a.txt")
                self.assertEqual(erro.exception.motivo, arquivos.CAMINHO_COM_LINK)

    def test_pasta_trocada_por_link_depois_de_aberta_nao_desvia_a_leitura(self):
        lstat_real = os.lstat
        for leitor in ("binario", "texto"):
            with self.subTest(leitor=leitor):
                movida = self.raiz / f"movida-{leitor}"
                trocada = []

                def trocar_e_conferir(*args, **kwargs):
                    if not trocada:
                        trocada.append(True)
                        os.rename(self.pasta, movida)
                        os.symlink(self.fora, self.pasta)
                    return lstat_real(*args, **kwargs)

                with mock.patch.object(arquivos.os, "lstat", trocar_e_conferir):
                    self.assertEqual(
                        self.ler(leitor, self.pasta / "a.txt"), "original\n"
                    )
                self.pasta.unlink()
                movida.rename(self.pasta)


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


class TesteAbrirParaAnexar(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.log = self.raiz / "ops.log"
        self.fora = self.raiz / "fora.txt"
        self.fora.write_text("original")

    def anexar(self, texto: str, caminho: Path | None = None) -> None:
        with arquivos.abrir_para_anexar(caminho or self.log) as arquivo:
            arquivo.write(texto)

    def test_cria_em_0600_mesmo_com_umask_zero_e_anexa(self):
        with umask(0):
            self.anexar("um\n")
            self.anexar("dois\n")
        self.assertEqual(self.log.read_text(), "um\ndois\n")
        self.assertEqual(modo(self.log), 0o600)

    def test_arquivo_existente_com_permissao_aberta_volta_a_0600(self):
        self.log.write_text("antes\n")
        self.log.chmod(0o644)
        self.anexar("depois\n")
        self.assertEqual(self.log.read_text(), "antes\ndepois\n")
        self.assertEqual(modo(self.log), 0o600)

    def test_link_no_nome_e_recusado_sem_tocar_no_alvo(self):
        self.log.symlink_to(self.fora)
        with self.assertRaises(arquivos.ArquivoRecusado) as erro:
            self.anexar("x")
        self.assertEqual(erro.exception.motivo, arquivos.NAO_COMUM)
        self.assertEqual(self.fora.read_text(), "original")

    def test_link_na_pasta_e_recusado_sem_criar_nada_no_alvo(self):
        alvo = self.raiz / "alvo"
        alvo.mkdir()
        (self.raiz / "logs").symlink_to(alvo)
        with self.assertRaises(arquivos.ArquivoRecusado) as erro:
            self.anexar("x", self.raiz / "logs" / "ops.log")
        self.assertEqual(erro.exception.motivo, arquivos.CAMINHO_COM_LINK)
        self.assertEqual(list(alvo.iterdir()), [])

    def test_fifo_e_pasta_no_nome_sao_recusadas_sem_bloquear(self):
        fifo = self.raiz / "fifo.log"
        os.mkfifo(fifo)
        pasta = self.raiz / "pasta.log"
        pasta.mkdir()
        for caminho in (fifo, pasta):
            with (
                self.subTest(caminho=caminho.name),
                limite_de_tempo(2),
                self.assertRaises(arquivos.ArquivoRecusado) as erro,
            ):
                self.anexar("x", caminho)
            self.assertEqual(erro.exception.motivo, arquivos.NAO_COMUM)

    def test_fifo_trocada_depois_do_lstat_e_recusada_sem_bloquear(self):
        lstat = os.lstat

        def trocar(nome, *args, **kwargs):
            resultado = lstat(nome, *args, **kwargs)
            os.unlink(nome, dir_fd=kwargs["dir_fd"])
            os.mkfifo(nome, dir_fd=kwargs["dir_fd"])
            return resultado

        self.log.write_text("")
        with (
            mock.patch.object(arquivos.os, "lstat", side_effect=trocar),
            limite_de_tempo(2),
            self.assertRaises(arquivos.ArquivoRecusado),
        ):
            self.anexar("x")

    def test_arquivo_de_outro_dono_e_recusado(self):
        self.log.write_text("")
        fstat = os.fstat

        def de_outro(descritor):
            campos = list(fstat(descritor))
            campos[4] = os.getuid() + 1
            return os.stat_result(campos)

        with (
            mock.patch.object(arquivos.os, "fstat", side_effect=de_outro),
            self.assertRaises(arquivos.ArquivoRecusado) as erro,
        ):
            self.anexar("x")
        self.assertEqual(erro.exception.motivo, arquivos.OUTRO_DONO)
        self.assertEqual(self.log.read_text(), "")


class TestePrepararArquivoPrivado(unittest.TestCase):
    """Arquivo que outro programa abre pelo caminho (o banco SQLite)."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.banco = self.raiz / "ops.db"
        self.fora = self.raiz / "fora.txt"
        self.fora.write_text("original")

    def preparar(self, nome: str = "ops.db") -> None:
        with arquivos.abrir_pasta(self.raiz) as pasta:
            arquivos.preparar_arquivo_privado(pasta, nome)

    def test_cria_vazio_em_0600_mesmo_com_umask_zero(self):
        with umask(0):
            self.preparar()
        self.assertEqual(self.banco.read_bytes(), b"")
        self.assertEqual(modo(self.banco), 0o600)

    def test_existente_mantem_o_conteudo_e_volta_a_0600(self):
        self.banco.write_bytes(b"dados")
        self.banco.chmod(0o644)
        self.preparar()
        self.assertEqual(self.banco.read_bytes(), b"dados")
        self.assertEqual(modo(self.banco), 0o600)

    def test_link_no_nome_e_recusado_sem_tocar_no_alvo(self):
        self.banco.symlink_to(self.fora)
        self.fora.chmod(0o644)
        with self.assertRaises(arquivos.ArquivoRecusado) as erro:
            self.preparar()
        self.assertEqual(erro.exception.motivo, arquivos.NAO_COMUM)
        self.assertEqual(self.fora.read_text(), "original")
        self.assertEqual(modo(self.fora), 0o644)

    def test_fifo_e_pasta_sao_recusadas_sem_bloquear(self):
        os.mkfifo(self.raiz / "fifo.db")
        (self.raiz / "pasta.db").mkdir()
        for nome in ("fifo.db", "pasta.db"):
            with (
                self.subTest(nome=nome),
                limite_de_tempo(2),
                self.assertRaises(arquivos.ArquivoRecusado) as erro,
            ):
                self.preparar(nome)
            self.assertEqual(erro.exception.motivo, arquivos.NAO_COMUM)

    def test_arquivo_de_outro_dono_e_recusado_sem_mudar_o_modo(self):
        self.banco.write_bytes(b"")
        self.banco.chmod(0o644)
        fstat = os.fstat

        def de_outro(descritor):
            campos = list(fstat(descritor))
            campos[4] = os.geteuid() + 1
            return os.stat_result(campos)

        with (
            mock.patch.object(arquivos.os, "fstat", side_effect=de_outro),
            self.assertRaises(arquivos.ArquivoRecusado) as erro,
        ):
            self.preparar()
        self.assertEqual(erro.exception.motivo, arquivos.OUTRO_DONO)
        self.assertEqual(modo(self.banco), 0o644)

    def test_nome_com_barra_ou_ponto_ponto_e_recusado(self):
        for nome in ("../ops.db", "sub/ops.db", "..", ""):
            with self.subTest(nome=nome), self.assertRaises(ValueError):
                self.preparar(nome)


if __name__ == "__main__":
    unittest.main()

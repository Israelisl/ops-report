import os
import socket
import unittest
from unittest import mock

from ops_report import dono
from ops_report.arquivos import ArquivoRecusado

CABECALHO = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when "
    "retrnsmt   uid  timeout inode\n"
)


def linha(
    local: str, remoto: str, estado: str = "01", uid: int = 1000, inode: int = 12345
) -> str:
    return (
        f"   0: {local} {remoto} {estado} 00000000:00000000 00:00000000 "
        f"00000000  {uid}        0 {inode} 1 0000000000000000 20 4 30 10 -1\n"
    )


# 127.0.0.1:50000 -> 127.0.0.1:5000 é o socket do cliente; o inverso é o do
# servidor. Portas em hexadecimal: 50000 = C350, 5000 = 1388.
CLIENTE = "0100007F:C350"
SERVIDOR = "0100007F:1388"
CLIENTE_V6 = "0000000000000000FFFF00000100007F:C350"
CLIENTE_V6_LOOPBACK = "00000000000000000000000001000000:C350"
SERVIDOR_V6 = "0000000000000000FFFF00000100007F:1388"


class TestDonos(unittest.TestCase):
    def test_acha_o_dono_do_socket_do_cliente(self):
        texto = (
            CABECALHO
            + linha(SERVIDOR, CLIENTE, uid=1000)
            + linha(CLIENTE, SERVIDOR, uid=1001)
        )
        self.assertEqual(dono.donos(texto, 50000, 5000), {1001})

    def test_ipv6_mapeado_e_loopback_v6(self):
        texto = CABECALHO + linha(CLIENTE_V6, SERVIDOR_V6, uid=1002)
        self.assertEqual(dono.donos(texto, 50000, 5000), {1002})
        texto = CABECALHO + linha(CLIENTE_V6_LOOPBACK, SERVIDOR_V6, uid=1003)
        self.assertEqual(dono.donos(texto, 50000, 5000), {1003})

    def test_ignora_outro_estado_outra_porta_e_fora_do_loopback(self):
        texto = (
            CABECALHO
            + linha(CLIENTE, SERVIDOR, estado="0A")
            + linha("0100007F:C351", SERVIDOR)
            + linha(CLIENTE, "0100007F:1389")
            + linha("0A00000A:C350", SERVIDOR)
        )
        self.assertEqual(dono.donos(texto, 50000, 5000), set())

    def test_linha_fora_do_formato_e_ignorada_sem_erro(self):
        for lixo in (
            "lixo\n",
            "   0: ZZZZ:1 0100007F:1388 01 x x x 1000\n",
            "   0: 0100007F:C350 0100007F:1388 01 x x x naoenumero\n",
            "   0: 0100007F 0100007F:1388 01 x x x 1000\n",
            "\x00\x00\n",
        ):
            with self.subTest(lixo=lixo):
                self.assertEqual(dono.donos(CABECALHO + lixo, 50000, 5000), set())


class TestUidDaConexao(unittest.TestCase):
    def test_conexao_real_e_do_usuario_do_processo(self):
        with socket.create_server(("127.0.0.1", 0)) as servidor:
            porta_servidor = servidor.getsockname()[1]
            with socket.create_connection(("127.0.0.1", porta_servidor)) as cliente:
                aceita, _ = servidor.accept()
                with aceita:
                    porta_cliente = cliente.getsockname()[1]
                    uid = dono.uid_da_conexao(porta_cliente, porta_servidor)
        self.assertEqual(uid, os.getuid())

    def test_sem_conexao_correspondente_da_none(self):
        self.assertIsNone(dono.uid_da_conexao(1, 1))

    def test_dois_donos_para_a_mesma_conexao_da_none(self):
        texto = (
            CABECALHO
            + linha(CLIENTE, SERVIDOR, uid=1)
            + linha(CLIENTE_V6, SERVIDOR_V6, uid=2)
        )
        with mock.patch.object(dono, "_ler_tabela", return_value=texto):
            self.assertIsNone(dono.uid_da_conexao(50000, 5000))

    def test_tabela_ilegivel_da_none(self):
        for erro in (OSError("x"), ArquivoRecusado("acima do limite", "x")):
            with self.subTest(erro=type(erro).__name__):
                with mock.patch.object(dono, "ler_arquivo_comum", side_effect=erro):
                    self.assertIsNone(dono.uid_da_conexao(50000, 5000))

    def test_porta_invalida_da_none(self):
        for porta in (0, -1, 70000):
            with self.subTest(porta=porta):
                self.assertIsNone(dono.uid_da_conexao(porta, 5000))


class ConexaoFalsa:
    """Cliente em 127.0.0.1:50000 ligado a 127.0.0.1:5000, sem socket."""

    def __init__(self, local=("127.0.0.1", 50000), remoto=("127.0.0.1", 5000)):
        self.getsockname = lambda: local
        self.getpeername = lambda: remoto


class TestUidDoServidor(unittest.TestCase):
    def uid(self, *linhas: str, conexao=None) -> int | None:
        tabelas = {"tcp": CABECALHO + "".join(linhas), "tcp6": CABECALHO}
        with mock.patch.object(dono, "_ler_tabela", side_effect=tabelas.get):
            return dono.uid_do_servidor(conexao or ConexaoFalsa())

    def test_conexao_real_aceita_e_do_usuario_do_processo(self):
        for familia, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with (
                self.subTest(host=host),
                socket.create_server((host, 0), family=familia) as servidor,
                socket.create_connection(servidor.getsockname()[:2]) as cliente,
            ):
                aceita, _ = servidor.accept()
                with aceita:
                    self.assertEqual(dono.uid_do_servidor(cliente), os.getuid())

    def test_conexao_real_que_ninguem_aceitou_da_none(self):
        """O kernel completa a conexão sozinho; ainda não há quem responda."""
        with (
            socket.create_server(("127.0.0.1", 0)) as servidor,
            socket.create_connection(servidor.getsockname()) as cliente,
        ):
            self.assertIsNone(dono.uid_do_servidor(cliente))

    def test_le_o_lado_do_servidor_e_nao_o_do_cliente(self):
        self.assertEqual(
            self.uid(
                linha(CLIENTE, SERVIDOR, uid=1000), linha(SERVIDOR, CLIENTE, uid=1001)
            ),
            1001,
        )

    def test_mesmas_portas_em_outro_endereco_do_loopback_nao_valem(self):
        """Quem não aceita a conexão não pode apontar para a de outro servidor."""
        self.assertIsNone(self.uid(linha("0200007F:1388", "0300007F:C350")))
        self.assertIsNone(
            self.uid(
                linha(SERVIDOR, CLIENTE),
                conexao=ConexaoFalsa(("::1", 50000, 0, 0), ("::1", 5000, 0, 0)),
            )
        )

    def test_ipv4_mapeado_em_ipv6_e_o_mesmo_endereco(self):
        conexao = ConexaoFalsa(
            ("::ffff:127.0.0.1", 50000, 0, 0), ("::ffff:127.0.0.1", 5000, 0, 0)
        )
        self.assertEqual(self.uid(linha(SERVIDOR, CLIENTE, uid=7), conexao=conexao), 7)

    def test_socket_sem_inode_ainda_nao_tem_dono(self):
        """Antes do accept, parte dos kernels mostra uid 0: não é o root."""
        self.assertIsNone(self.uid(linha(SERVIDOR, CLIENTE, uid=0, inode=0)))

    def test_dois_donos_e_tabela_vazia_dao_none(self):
        self.assertIsNone(
            self.uid(linha(SERVIDOR, CLIENTE, uid=1), linha(SERVIDOR, CLIENTE, uid=2))
        )
        self.assertIsNone(self.uid())

    def test_tabela_ilegivel_ou_socket_fechado_da_none(self):
        for erro in (OSError("x"), ArquivoRecusado("acima do limite", "x")):
            with self.subTest(erro=type(erro).__name__):
                with mock.patch.object(dono, "ler_arquivo_comum", side_effect=erro):
                    self.assertIsNone(dono.uid_do_servidor(ConexaoFalsa()))
        fechado = socket.socket()
        fechado.close()
        self.assertIsNone(dono.uid_do_servidor(fechado))


if __name__ == "__main__":
    unittest.main()

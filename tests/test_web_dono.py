import os
import socket
import unittest
from unittest import mock

from ops_report.arquivos import ArquivoRecusado
from ops_report.web import dono

CABECALHO = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when "
    "retrnsmt   uid  timeout inode\n"
)


def linha(local: str, remoto: str, estado: str = "01", uid: int = 1000) -> str:
    return (
        f"   0: {local} {remoto} {estado} 00000000:00000000 00:00000000 "
        f"00000000  {uid}        0 12345 1 0000000000000000 20 4 30 10 -1\n"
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


if __name__ == "__main__":
    unittest.main()

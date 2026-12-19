"""Usuário dono de uma conexão TCP local, pela tabela do kernel em /proc.

A API e o painel só atendem o usuário que roda o programa: outro usuário da
máquina alcança 127.0.0.1, mas não deve chegar nem ao limite de pedidos nem
à senha. O socket do cliente aparece em /proc/<pid>/net/tcp (ou tcp6) com
porta local = porta do cliente e porta remota = porta do servidor, e a
coluna uid diz de quem ele é. Só Linux.
"""

import ipaddress
import os
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado, ler_arquivo_comum

TABELAS = ("tcp", "tcp6")
# Uma linha tem uns 150 bytes: 8 MiB comportam dezenas de milhares de
# conexões. Tabela maior é recusada e a conexão fica sem dono conhecido.
MAX_TABELA = 8 * 1024 * 1024
ESTABELECIDA = "01"
COLUNA_UID = 7
MIN_COLUNAS = 8


def _ler_tabela(nome: str) -> str:
    # /proc/net é um link para self/net; o caminho pelo pid não passa por link.
    caminho = Path("/proc") / str(os.getpid()) / "net" / nome
    return ler_arquivo_comum(caminho, MAX_TABELA).decode("ascii", "replace")


def _endereco(campo: str) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]:
    """ "0100007F:1388" vira (127.0.0.1, 5000); levanta ValueError fora do formato.

    O kernel escreve o IP como palavras de 32 bits na ordem do processador
    (little-endian no x86 e no ARM do Linux comum) e a porta em big-endian.
    """
    ip_hex, porta_hex = campo.split(":")
    bruto = bytes.fromhex(ip_hex)
    if len(bruto) not in (4, 16):
        raise ValueError("endereço fora do formato")
    ip = b"".join(bruto[i : i + 4][::-1] for i in range(0, len(bruto), 4))
    endereco = ipaddress.ip_address(ip)
    if isinstance(endereco, ipaddress.IPv6Address) and endereco.ipv4_mapped:
        endereco = endereco.ipv4_mapped
    return endereco, int(porta_hex, 16)


def donos(texto: str, porta_cliente: int, porta_servidor: int) -> set[int]:
    """uids dos sockets locais porta_cliente -> porta_servidor, só no loopback."""
    achados = set()
    for linha in texto.splitlines()[1:]:
        colunas = linha.split()
        if len(colunas) < MIN_COLUNAS or colunas[3] != ESTABELECIDA:
            continue
        try:
            local, porta_local = _endereco(colunas[1])
            remoto, porta_remota = _endereco(colunas[2])
            uid = int(colunas[COLUNA_UID])
        except ValueError:
            continue
        if (
            porta_local == porta_cliente
            and porta_remota == porta_servidor
            and local.is_loopback
            and remoto.is_loopback
        ):
            achados.add(uid)
    return achados


def uid_da_conexao(porta_cliente: int, porta_servidor: int) -> int | None:
    """Dono do socket do cliente; None se não houver um único dono legível."""
    if not (0 < porta_cliente < 65536 and 0 < porta_servidor < 65536):
        return None
    achados: set[int] = set()
    for tabela in TABELAS:
        try:
            texto = _ler_tabela(tabela)
        except (ArquivoRecusado, OSError):
            return None
        achados |= donos(texto, porta_cliente, porta_servidor)
    return achados.pop() if len(achados) == 1 else None

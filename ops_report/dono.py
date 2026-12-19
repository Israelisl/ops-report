"""Usuário dono de uma conexão TCP local, pela tabela do kernel em /proc.

Serve aos dois lados. A API e o painel só atendem o usuário que roda o
programa: outro usuário da máquina alcança 127.0.0.1, mas não deve chegar nem
ao limite de pedidos nem à senha. E a CLI só manda o token a um servidor do
próprio usuário: com a API parada, outro usuário pode ouvir na porta dela.

Cada ponta da conexão é uma linha em /proc/<pid>/net/tcp (ou tcp6), com o
endereço dela como local e o da outra ponta como remoto; a coluna uid diz de
quem ela é. Só Linux.
"""

import ipaddress
import os
import socket
from collections.abc import Iterator
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado, ler_arquivo_comum

TABELAS = ("tcp", "tcp6")
# Uma linha tem uns 150 bytes: 8 MiB comportam dezenas de milhares de
# conexões. Tabela maior é recusada e a conexão fica sem dono conhecido.
MAX_TABELA = 8 * 1024 * 1024
ESTABELECIDA = "01"
COLUNA_UID = 7
COLUNA_INODE = 9
MIN_COLUNAS = 8

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Ponta = tuple[IP, int]


def _ler_tabela(nome: str) -> str:
    # /proc/net é um link para self/net; o caminho pelo pid não passa por link.
    caminho = Path("/proc") / str(os.getpid()) / "net" / nome
    return ler_arquivo_comum(caminho, MAX_TABELA).decode("ascii", "replace")


def _sem_mapeamento(endereco: IP) -> IP:
    """::ffff:127.0.0.1 é o 127.0.0.1 visto por um socket IPv6."""
    if isinstance(endereco, ipaddress.IPv6Address) and endereco.ipv4_mapped:
        return endereco.ipv4_mapped
    return endereco


def _endereco(campo: str) -> Ponta:
    """ "0100007F:1388" vira (127.0.0.1, 5000); levanta ValueError fora do formato.

    O kernel escreve o IP como palavras de 32 bits na ordem do processador
    (little-endian no x86 e no ARM do Linux comum) e a porta em big-endian.
    """
    ip_hex, porta_hex = campo.split(":")
    bruto = bytes.fromhex(ip_hex)
    if len(bruto) not in (4, 16):
        raise ValueError("endereço fora do formato")
    ip = b"".join(bruto[i : i + 4][::-1] for i in range(0, len(bruto), 4))
    return _sem_mapeamento(ipaddress.ip_address(ip)), int(porta_hex, 16)


def _conexoes(texto: str) -> Iterator[tuple[Ponta, Ponta, list[str]]]:
    """(local, remoto, colunas) de cada conexão estabelecida no loopback."""
    for linha in texto.splitlines()[1:]:
        colunas = linha.split()
        if len(colunas) < MIN_COLUNAS or colunas[3] != ESTABELECIDA:
            continue
        try:
            local, remoto = _endereco(colunas[1]), _endereco(colunas[2])
        except ValueError:
            continue
        if local[0].is_loopback and remoto[0].is_loopback:
            yield local, remoto, colunas


def donos(texto: str, porta_cliente: int, porta_servidor: int) -> set[int]:
    """uids dos sockets locais porta_cliente -> porta_servidor, só no loopback."""
    achados = set()
    for local, remoto, colunas in _conexoes(texto):
        if local[1] == porta_cliente and remoto[1] == porta_servidor:
            try:
                achados.add(int(colunas[COLUNA_UID]))
            except ValueError:
                continue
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


def _ponta(nome: tuple) -> Ponta:
    """(ip, porta) de getsockname ou getpeername; o IPv6 traz mais dois campos."""
    return _sem_mapeamento(ipaddress.ip_address(nome[0])), nome[1]


def uid_do_servidor(conexao: socket.socket) -> int | None:
    """Dono do socket que atende esta conexão, já aberta pelo lado do cliente.

    Compara IP e porta das duas pontas: só com as portas, quem ouve em ::1 e
    não aceita a conexão passaria pelo servidor legítimo de 127.0.0.1. None se
    a conexão sair do loopback, se não houver um único dono legível ou se
    ninguém a aceitou ainda (o kernel a completa sozinho; até o accept ela não
    tem inode, e parte dos kernels mostra uid 0).
    """
    try:
        cliente = _ponta(conexao.getsockname())
        servidor = _ponta(conexao.getpeername())
        textos = [_ler_tabela(tabela) for tabela in TABELAS]
    except (ArquivoRecusado, OSError, ValueError):
        return None
    achados = set()
    for texto in textos:
        for local, remoto, colunas in _conexoes(texto):
            if (local, remoto) == (servidor, cliente):
                try:
                    aceita = int(colunas[COLUNA_INODE]) != 0
                    achados.add(int(colunas[COLUNA_UID]) if aceita else None)
                except (ValueError, IndexError):
                    return None
    return achados.pop() if len(achados) == 1 else None

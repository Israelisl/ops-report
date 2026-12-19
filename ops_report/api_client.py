"""Envio do resumo da execução para a API: POST /v1/reports com o token.

Nenhuma falha daqui derruba a execução: enviar_relatorio devolve False e
quem chama transforma isso em aviso. O corpo da resposta nunca é lido.

No loopback não há certificado que identifique o servidor, e com a API parada
qualquer usuário da máquina pode ouvir na porta dela. Por isso cada conexão é
conferida depois de aberta e antes do primeiro byte do pedido: se o socket do
outro lado não for do usuário do programa, nada é enviado.
"""

import dataclasses
import functools
import http.client
import io
import json
import logging
import os
import socket
import time
from collections.abc import Callable, Sequence

import requests
from urllib3.connection import HTTPConnection, HTTPSConnection

from ops_report import dono
from ops_report.config import ConfigClienteAPI, e_loopback
from ops_report.models import Rejeicao, ResumoExecucao

logger = logging.getLogger(__name__)

# Iguais aos da API (web/relatorio.py e web/app.py); um teste confere.
MAX_REJEICOES = 1000
MAX_BYTES_CORPO = 1024 * 1024
TIMEOUT = (3, 10)
TENTATIVAS = 3
ESPERAS = (1.0, 2.0)
# Vale para o envio inteiro, com todas as tentativas e esperas. O TIMEOUT é só
# por operação: um servidor que goteja um byte por vez nunca o estoura.
PRAZO_TOTAL = 30.0
# A resposta da API tem menos de 1 KiB; só status e cabeçalhos são lidos.
MAX_BYTES_RESPOSTA = 64 * 1024
# Bem menor que o teto: o padrão do Python (128 KiB) o passaria numa leitura.
BLOCO_LEITURA = 8 * 1024
BLOCO_ENVIO = 16 * 1024
# Ignora HTTP_PROXY, HTTPS_PROXY e ALL_PROXY do ambiente: o token só vai
# para o endereço da API_URL.
SEM_PROXY = {"http": None, "https": None, "all": None}
REGISTRADO = (201, 409)
# O servidor só tem dono depois do accept, que pode vir logo após a conexão.
ESPERA_DONO = 2.0
INTERVALO_DONO = 0.02


class ServidorDeOutroDono(Exception):
    """O servidor no loopback não é do usuário do programa, ou não se sabe.

    Não herda de OSError: o urllib3 a trocaria por um erro de rede genérico.
    """


def _ate_o_prazo(timeout: float, prazo: float) -> float:
    """Timeout da próxima operação, sem passar do prazo total."""
    restante = prazo - time.monotonic()
    if restante <= 0:
        raise TimeoutError("prazo total da API esgotado")
    return min(timeout, restante)


class _LeituraLimitada(io.RawIOBase):
    """Leitura do socket com prazo total e teto de bytes.

    O http.client limita cada linha e o número de cabeçalhos, mas não o tempo
    nem as respostas 100 Continue seguidas. Prazo e teto viram OSError, que o
    requests converte em erro de rede.
    """

    def __init__(self, conexao: socket.socket, prazo: float) -> None:
        super().__init__()
        self._conexao = conexao
        self._bruto = conexao.makefile("rb", buffering=0)
        self._prazo = prazo
        self._lidos = 0

    def readable(self) -> bool:
        return True

    def readinto(self, destino) -> int | None:
        self._conexao.settimeout(_ate_o_prazo(TIMEOUT[1], self._prazo))
        lidos = self._bruto.readinto(destino)
        self._lidos += lidos or 0
        if self._lidos > MAX_BYTES_RESPOSTA:
            raise ConnectionError("resposta da API acima do limite de bytes")
        return lidos

    def close(self) -> None:
        self._bruto.close()
        super().close()


class _Resposta(http.client.HTTPResponse):
    def __init__(self, conexao: socket.socket, *args, prazo: float, **kwargs) -> None:
        super().__init__(conexao, *args, **kwargs)
        self.fp.close()
        self.fp = io.BufferedReader(_LeituraLimitada(conexao, prazo), BLOCO_LEITURA)


def _conferir_dono(conexao: socket.socket, prazo: float) -> None:
    limite = min(time.monotonic() + ESPERA_DONO, prazo)
    uid = dono.uid_do_servidor(conexao)
    while uid is None and time.monotonic() < limite:
        time.sleep(INTERVALO_DONO)
        uid = dono.uid_do_servidor(conexao)
    if uid != os.getuid():
        raise ServidorDeOutroDono


class _Limitada:
    """Prazo total na conexão, no envio e na leitura, e teto na resposta."""

    def __init__(self, *args, prazo: float, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._prazo = prazo
        self.response_class = functools.partial(_Resposta, prazo=prazo)

    def connect(self) -> None:
        self.timeout = _ate_o_prazo(self.timeout, self._prazo)
        super().connect()

    def send(self, dados: bytes) -> None:
        # Em blocos de um registro TLS: no TLS o timeout vale por registro.
        if self.sock is None:
            self.connect()
        for inicio in range(0, len(dados), BLOCO_ENVIO):
            self.sock.settimeout(_ate_o_prazo(TIMEOUT[1], self._prazo))
            super().send(dados[inicio : inicio + BLOCO_ENVIO])


class _ConexaoHTTP(_Limitada, HTTPConnection):
    """Confere no connect, então vale para o socket que leva o pedido."""

    def connect(self) -> None:
        super().connect()
        # http só existe no loopback (config._url_api): confere sempre.
        _conferir_dono(self.sock, self._prazo)


class _ConexaoHTTPS(_Limitada, HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        # Fora do loopback quem identifica o servidor é o certificado.
        if e_loopback(self.host):
            _conferir_dono(self.sock, self._prazo)


class _Adaptador(requests.adapters.HTTPAdapter):
    """Faz o requests abrir as conexões com as classes acima."""

    def __init__(self, prazo: float) -> None:
        super().__init__()
        self._prazo = prazo

    def get_connection_with_tls_context(self, *args, **kwargs):
        pool = super().get_connection_with_tls_context(*args, **kwargs)
        classe = _ConexaoHTTPS if pool.scheme == "https" else _ConexaoHTTP
        pool.ConnectionCls = functools.partial(classe, prazo=self._prazo)
        return pool


class _Sessao(requests.Session):
    def get_redirect_target(self, resp: requests.Response) -> None:
        """Nunca há destino: com um, o requests leria o corpo inteiro do 3xx."""


class _Bearer(requests.auth.AuthBase):
    """Passar auth impede o requests de trocar o cabeçalho pelo do ~/.netrc."""

    def __init__(self, token: str) -> None:
        self._token = token

    def __call__(self, pedido: requests.PreparedRequest) -> requests.PreparedRequest:
        pedido.headers["Authorization"] = f"Bearer {self._token}"
        return pedido


def montar_relatorio(
    resumo: ResumoExecucao, rejeicoes: Sequence[Rejeicao], arquivo: str | None = None
) -> dict:
    """Resumo, nome do CSV (sem a pasta) e as primeiras MAX_REJEICOES rejeições.

    As contagens são as reais, mesmo com a lista cortada.
    """
    relatorio = resumo.para_dict()
    relatorio["arquivo"] = arquivo
    relatorio["rejeicoes"] = [
        dataclasses.asdict(rejeicao) for rejeicao in rejeicoes[:MAX_REJEICOES]
    ]
    return relatorio


def codificar(relatorio: dict) -> bytes:
    """JSON em UTF-8 que cabe no limite da API.

    Só com valores longos fora do ASCII 1000 rejeições passam de 1 MiB; aí a
    lista é cortada pela metade até caber (as contagens não mudam).
    """
    corpo = json.dumps(relatorio, ensure_ascii=False).encode("utf-8")
    while len(corpo) > MAX_BYTES_CORPO and relatorio["rejeicoes"]:
        relatorio["rejeicoes"] = relatorio["rejeicoes"][
            : len(relatorio["rejeicoes"]) // 2
        ]
        corpo = json.dumps(relatorio, ensure_ascii=False).encode("utf-8")
    return corpo


def _tentar(config: ConfigClienteAPI, corpo: bytes, prazo: float) -> int | str:
    """Código HTTP da resposta ou o nome do tipo do erro."""
    try:
        with _Sessao() as sessao:
            sessao.mount("http://", _Adaptador(prazo))
            sessao.mount("https://", _Adaptador(prazo))
            with sessao.post(
                f"{config.url}/v1/reports",
                data=corpo,
                headers={"Content-Type": "application/json"},
                auth=_Bearer(config.token),
                timeout=TIMEOUT,
                verify=True,
                allow_redirects=False,
                proxies=SEM_PROXY,
                stream=True,
            ) as resposta:
                return resposta.status_code
    except requests.Timeout:
        return "Timeout"
    except (requests.RequestException, ServidorDeOutroDono) as erro:
        return type(erro).__name__


def _transitorio(resultado: int | str) -> bool:
    if isinstance(resultado, int):
        return resultado >= 500
    return resultado == "Timeout"


def enviar_relatorio(
    config: ConfigClienteAPI,
    relatorio: dict,
    esperar: Callable[[float], object] = time.sleep,
) -> bool:
    """True se a API registrou (201, ou 409 de um envio anterior que chegou).

    Repete só em 5xx e timeout, até TENTATIVAS vezes com espera crescente.
    400, 401, 413, 429, redirecionamento e conexão recusada não repetem.
    """
    corpo = codificar(relatorio)
    prazo = time.monotonic() + PRAZO_TOTAL
    tentativas = 0
    resultado: int | str = "nenhuma tentativa"
    while tentativas < TENTATIVAS:
        if tentativas:
            esperar(ESPERAS[tentativas - 1])
        tentativas += 1
        resultado = _tentar(config, corpo, prazo)
        if not _transitorio(resultado) or time.monotonic() >= prazo:
            break
    if resultado in REGISTRADO:
        logger.info("API: relatório registrado (código %s)", resultado)
        return True
    logger.warning(
        "API: relatório não registrado (%s, %d tentativa(s))", resultado, tentativas
    )
    return False

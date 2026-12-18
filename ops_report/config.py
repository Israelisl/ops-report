import ipaddress
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from ops_report.arquivos import sem_bloquear

CAMINHO_ENV = Path(__file__).resolve().parent.parent / ".env"
MAX_BYTES_ENV = 16 * 1024
MAX_DESTINATARIOS = 10
MAX_SENHA = 256
OBRIGATORIAS = ("SMTP_HOST", "SMTP_PORTA", "SMTP_REMETENTE", "SMTP_DESTINATARIOS")

LINHA = re.compile(r"([A-Z][A-Z0-9_]{0,63})\s*=\s*(.*)")
ROTULO = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOST = re.compile(rf"{ROTULO}(?:\.{ROTULO}){{0,126}}")
PORTA = re.compile(r"[0-9]{1,5}")
# Só dígitos ASCII: recusa sinal, nan, inf, notação científica e dígitos de
# outras escritas, que float() aceitaria.
PERCENTUAL = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,2})?")
# Só ASCII sem espaço, vírgula, sinais de maior e menor nem quebra de linha:
# um endereço assim não carrega nome de exibição nem cabeçalho extra.
EMAIL = re.compile(rf"[A-Za-z0-9._%+-]{{1,64}}@{ROTULO}(?:\.{ROTULO}){{1,126}}")


class ConfigInvalida(Exception):
    """A mensagem cita nomes de variáveis e motivos, nunca valores do .env."""


@dataclass(frozen=True)
class ConfigSMTP:
    host: str
    porta: int
    remetente: str
    destinatarios: tuple[str, ...]
    tls: bool
    usuario: str | None = None
    senha: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class LimitesHealth:
    """Percentuais: alerta com CPU ou memória acima do máximo, disco livre abaixo."""

    cpu_max: float = 80.0
    memoria_max: float = 90.0
    disco_livre_min: float = 20.0


def _ler_bytes(caminho: Path) -> bytes:
    try:
        with open(caminho, "rb", opener=sem_bloquear) as arquivo:
            info = os.fstat(arquivo.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ConfigInvalida(".env não é um arquivo comum")
            permissao = stat.S_IMODE(info.st_mode)
            if permissao & 0o077:
                raise ConfigInvalida(
                    f".env com permissão {permissao:04o}; use chmod 600 .env"
                )
            if info.st_uid != os.getuid():
                raise ConfigInvalida(".env pertence a outro usuário")
            conteudo = arquivo.read(MAX_BYTES_ENV + 1)
    except OSError as erro:
        raise ConfigInvalida(
            f".env não pôde ser aberto ({type(erro).__name__})"
        ) from None
    if len(conteudo) > MAX_BYTES_ENV:
        raise ConfigInvalida(f".env acima de {MAX_BYTES_ENV} bytes")
    return conteudo


def ler_env(caminho: Path) -> dict[str, str]:
    """Lê NOME=valor do .env, recusando arquivo legível por grupo ou outros.

    A permissão é conferida no descritor já aberto, que é o arquivo de fato
    lido. Nenhum erro repete conteúdo do arquivo.
    """
    try:
        texto = _ler_bytes(caminho).decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigInvalida(".env não está em UTF-8") from None
    valores: dict[str, str] = {}
    for numero, linha in enumerate(texto.splitlines(), 1):
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        casamento = LINHA.fullmatch(linha)
        if not casamento:
            raise ConfigInvalida(f"linha {numero} do .env fora do formato NOME=valor")
        nome, valor = casamento.groups()
        if nome in valores:
            raise ConfigInvalida(f"{nome} repetida no .env")
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        valores[nome] = valor
    return valores


def _local(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _porta(valor: str) -> int:
    if PORTA.fullmatch(valor) and 1 <= int(valor) <= 65535:
        return int(valor)
    raise ConfigInvalida("SMTP_PORTA inválida")


def _destinatarios(valor: str) -> tuple[str, ...]:
    enderecos = [parte.strip() for parte in valor.split(",")]
    if len(enderecos) > MAX_DESTINATARIOS * 2 or not all(
        EMAIL.fullmatch(e) for e in enderecos
    ):
        raise ConfigInvalida("SMTP_DESTINATARIOS com endereço inválido")
    unicos = tuple(dict.fromkeys(enderecos))
    if len(unicos) > MAX_DESTINATARIOS:
        raise ConfigInvalida(f"SMTP_DESTINATARIOS acima de {MAX_DESTINATARIOS}")
    return unicos


def carregar_smtp(caminho: Path = CAMINHO_ENV) -> ConfigSMTP:
    """Valida o SMTP do .env na partida; fora do loopback, TLS é obrigatório."""
    valores = ler_env(caminho)
    faltando = [nome for nome in OBRIGATORIAS if not valores.get(nome)]
    if faltando:
        raise ConfigInvalida("faltam no .env: " + ", ".join(faltando))
    host = valores["SMTP_HOST"]
    if len(host) > 253 or not HOST.fullmatch(host):
        raise ConfigInvalida("SMTP_HOST inválido")
    remetente = valores["SMTP_REMETENTE"]
    if len(remetente) > 254 or not EMAIL.fullmatch(remetente):
        raise ConfigInvalida("SMTP_REMETENTE inválido")
    usuario = valores.get("SMTP_USUARIO") or None
    senha = valores.get("SMTP_SENHA") or None
    if (usuario is None) != (senha is None):
        raise ConfigInvalida("SMTP_USUARIO e SMTP_SENHA vão juntos")
    if usuario and (len(usuario) > 254 or not usuario.isprintable()):
        raise ConfigInvalida("SMTP_USUARIO inválido")
    if senha and (len(senha) > MAX_SENHA or not senha.isprintable()):
        raise ConfigInvalida("SMTP_SENHA inválida")
    tls = not _local(host)
    if usuario and not tls:
        raise ConfigInvalida(
            "credencial SMTP só com TLS, e o servidor em loopback não usa TLS"
        )
    return ConfigSMTP(
        host=host,
        porta=_porta(valores["SMTP_PORTA"]),
        remetente=remetente,
        destinatarios=_destinatarios(valores["SMTP_DESTINATARIOS"]),
        tls=tls,
        usuario=usuario,
        senha=senha,
    )


def _percentual(valores: dict[str, str], nome: str, padrao: float) -> float:
    if nome not in valores:
        return padrao
    valor = valores[nome]
    if PERCENTUAL.fullmatch(valor) and 0 <= float(valor) <= 100:
        return float(valor)
    raise ConfigInvalida(f"{nome} inválido: use um número de 0 a 100")


def carregar_health(caminho: Path = CAMINHO_ENV) -> LimitesHealth:
    """Valida os limites do health check na partida; ausente usa o padrão."""
    valores = ler_env(caminho)
    padrao = LimitesHealth()
    return LimitesHealth(
        cpu_max=_percentual(valores, "HEALTH_CPU_MAX", padrao.cpu_max),
        memoria_max=_percentual(valores, "HEALTH_MEMORIA_MAX", padrao.memoria_max),
        disco_livre_min=_percentual(
            valores, "HEALTH_DISCO_LIVRE_MIN", padrao.disco_livre_min
        ),
    )

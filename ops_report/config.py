import hmac
import ipaddress
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from ops_report.arquivos import ArquivoRecusado, ler_arquivo_comum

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

# Alfabeto de secrets.token_urlsafe: o token gerado com 32 bytes tem 43
# caracteres. Só ASCII, então compará-lo em bytes nunca falha por encoding.
TOKEN_API = re.compile(r"[A-Za-z0-9_-]{32,256}")
BANCO_PADRAO = CAMINHO_ENV.parent / "data" / "ops-report.db"
BANCO_DEMO = BANCO_PADRAO.with_name("demo.db")
LIMITE_GERAL_PADRAO = "60 per minute"
LIMITE_401_PADRAO = "10 per minute"
# Menor que o da API: o navegador repete a senha do painel a cada pedido,
# então quem erra é uma pessoa digitando ou alguém tentando adivinhar.
LIMITE_401_PAINEL_PADRAO = "5 per minute"
LIMITE_PDF_PADRAO = "10 per minute"
LIMITE_ENVIO_PADRAO = "5 per minute"
PORTA_API_PADRAO = 5000
API_URL_PADRAO = "http://127.0.0.1:5000"
MAX_URL = 2048
# secrets.token_urlsafe(32) dá em média uns 31 caracteres distintos em 43;
# menos de 16 indica token digitado ou copiado de exemplo ("a" * 43).
MIN_DISTINTOS_TOKEN = 16
GERAR_SEGREDO = "gere com secrets.token_urlsafe(32)"
MIN_SENHA_PAINEL = 16
MIN_DISTINTOS_SENHA = 10
# Senha que contém uma destas palavras (sem diferença de maiúsculas) é fraca.
# Só trechos de 5 ou mais caracteres: um sorteio praticamente nunca os forma,
# e senha toda em sequência ("abcd...", "1234...") cai na regra de sequência.
TRECHOS_FRACOS = (
    "senha",
    "password",
    "passwd",
    "admin",
    "operador",
    "painel",
    "opsreport",
    "ops-report",
    "qwerty",
    "12345",
    "abcde",
)
# Mais de 1/3 dos pares vizinhos iguais ou consecutivos ("aaaa", "abab",
# "0123") indica padrão; num sorteio isso quase nunca acontece.
MAX_FRACAO_SEQUENCIA = 1 / 3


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


@dataclass(frozen=True)
class ConfigAPI:
    """Configuração da API; o token é conferido aqui, então nenhuma API sobe com
    token fraco, venha ele do .env ou de quem cria a config direto."""

    token: str = field(repr=False)
    banco: Path = BANCO_PADRAO
    limite_geral: str = LIMITE_GERAL_PADRAO
    limite_401: str = LIMITE_401_PADRAO
    limite_401_painel: str = LIMITE_401_PAINEL_PADRAO
    limite_pdf: str = LIMITE_PDF_PADRAO
    limite_envio: str = LIMITE_ENVIO_PADRAO
    porta: int = PORTA_API_PADRAO
    # Sem senha, o painel fica desligado; a API segue de pé.
    senha_painel: str | None = field(default=None, repr=False)
    # Assina o formulário de envio de CSV; obrigatório com o painel ligado.
    segredo_painel: str | None = field(default=None, repr=False)

    @property
    def origem(self) -> str:
        """Endereço do painel, que o envio exige no cabeçalho Origin."""
        return f"http://127.0.0.1:{self.porta}"

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not TOKEN_API.fullmatch(self.token):
            raise ConfigInvalida(
                "API_TOKEN inválido: use 32 a 256 caracteres "
                "gerados com secrets.token_urlsafe(32)"
            )
        senha = self.senha_painel
        if senha is None:
            return
        if (
            not isinstance(senha, str)
            or not MIN_SENHA_PAINEL <= len(senha) <= MAX_SENHA
            or not senha.isprintable()
        ):
            raise ConfigInvalida(
                f"PAINEL_SENHA inválida: use {MIN_SENHA_PAINEL} a {MAX_SENHA} "
                "caracteres visíveis"
            )
        if senha_fraca(senha):
            raise ConfigInvalida(
                "PAINEL_SENHA fraca: gere com "
                'python -c "import secrets; print(secrets.token_urlsafe(24))"'
            )
        if hmac.compare_digest(senha.encode("utf-8"), self.token.encode("utf-8")):
            raise ConfigInvalida("PAINEL_SENHA não pode repetir o API_TOKEN")
        segredo = self.segredo_painel
        if segredo is None:
            raise ConfigInvalida(
                "falta no .env: PAINEL_SEGREDO, obrigatório com PAINEL_SENHA; "
                f"{GERAR_SEGREDO}"
            )
        if not isinstance(segredo, str) or not TOKEN_API.fullmatch(segredo):
            raise ConfigInvalida(
                f"PAINEL_SEGREDO inválido: use 32 a 256 caracteres; {GERAR_SEGREDO}"
            )
        if len(set(segredo)) < MIN_DISTINTOS_TOKEN:
            raise ConfigInvalida(
                f"PAINEL_SEGREDO fraco: poucos caracteres diferentes; {GERAR_SEGREDO}"
            )
        for outro in (senha, self.token):
            if hmac.compare_digest(segredo.encode("utf-8"), outro.encode("utf-8")):
                raise ConfigInvalida(
                    "PAINEL_SEGREDO não pode repetir o API_TOKEN nem a PAINEL_SENHA"
                )


def senha_fraca(senha: str) -> bool:
    """Pouca variedade, trecho óbvio ou padrão de sequência.

    Confere a forma, não a origem: uma senha de secrets.token_urlsafe(24)
    passa; "aaaa...", "abcabc...", "0123...", "SenhaDoPainel..." não.
    """
    if len(set(senha)) < MIN_DISTINTOS_SENHA:
        return True
    minusculas = senha.casefold()
    if any(trecho in minusculas for trecho in TRECHOS_FRACOS):
        return True
    pares = list(zip(senha, senha[1:]))
    seguidos = sum(1 for a, b in pares if abs(ord(a) - ord(b)) <= 1)
    return seguidos > MAX_FRACAO_SEQUENCIA * len(pares)


@dataclass(frozen=True)
class ConfigClienteAPI:
    """Destino do POST /v1/reports: URL já validada, sem barra no fim."""

    url: str
    token: str = field(repr=False)


def ler_env(caminho: Path) -> dict[str, str]:
    """Lê NOME=valor do .env, recusando arquivo legível por grupo ou outros.

    Dono, permissão e tamanho são conferidos por arquivos.ler_arquivo_comum.
    Nenhum erro repete conteúdo do arquivo.
    """
    try:
        texto = ler_arquivo_comum(caminho, MAX_BYTES_ENV, privado=True).decode("utf-8")
    except ArquivoRecusado as erro:
        raise ConfigInvalida(f".env {erro}") from None
    except OSError as erro:
        raise ConfigInvalida(
            f".env não pôde ser aberto ({type(erro).__name__})"
        ) from None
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


def _ascii_imprimivel(valor: str) -> bool:
    # O smtplib codifica usuário e senha em ASCII no login.
    return valor.isascii() and valor.isprintable()


def e_loopback(host: str) -> bool:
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
    if usuario and (len(usuario) > 254 or not _ascii_imprimivel(usuario)):
        raise ConfigInvalida("SMTP_USUARIO inválido")
    if senha and (len(senha) > MAX_SENHA or not _ascii_imprimivel(senha)):
        raise ConfigInvalida("SMTP_SENHA inválida")
    tls = not e_loopback(host)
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


def carregar_api(caminho: Path = CAMINHO_ENV) -> ConfigAPI:
    """Lê token, senha e segredo do .env; ausente ou fraco impede a partida.

    A variedade é exigida aqui e não no ConfigAPI: os testes usam um token
    fixo de pouca variedade, que este caminho recusa se for copiado para o .env.
    """
    valores = ler_env(caminho)
    token = valores.get("API_TOKEN")
    if not token:
        raise ConfigInvalida("falta no .env: API_TOKEN")
    return ConfigAPI(
        token=_token_forte(token),
        senha_painel=valores.get("PAINEL_SENHA") or None,
        segredo_painel=valores.get("PAINEL_SEGREDO") or None,
    )


def _token_forte(token: str) -> str:
    ConfigAPI(token=token)
    if len(set(token)) < MIN_DISTINTOS_TOKEN:
        raise ConfigInvalida(
            "API_TOKEN fraco: poucos caracteres diferentes; "
            "gere com secrets.token_urlsafe(32)"
        )
    return token


def _url_api(url: str) -> str:
    """http(s) com host e porta, sem usuário, caminho, query nem fragmento.

    Fora do loopback só https: o token vai no cabeçalho de cada envio.
    """
    if len(url) > MAX_URL or not (url.isascii() and url.isprintable()):
        raise ConfigInvalida("API_URL inválida")
    try:
        partes = urllib.parse.urlsplit(url)
        porta = partes.port
    except ValueError:
        raise ConfigInvalida("API_URL inválida") from None
    host = partes.hostname or ""
    if (
        partes.scheme not in ("http", "https")
        or partes.username is not None
        or partes.password is not None
        or partes.path not in ("", "/")
        or partes.query
        or partes.fragment
        or url.endswith(("?", "#"))
        or porta == 0
        or not (e_loopback(host) or (len(host) <= 253 and HOST.fullmatch(host)))
    ):
        raise ConfigInvalida("API_URL inválida")
    if partes.scheme == "http" and not e_loopback(host):
        raise ConfigInvalida("API_URL inválida: fora do loopback use https")
    return url.rstrip("/")


def carregar_cliente_api(caminho: Path = CAMINHO_ENV) -> ConfigClienteAPI | None:
    """Destino do envio do relatório; sem API_TOKEN o envio fica desligado.

    A CLI roda completa sem a API. Valor presente e inválido é erro de
    configuração, como no resto do .env.
    """
    valores = ler_env(caminho)
    token = valores.get("API_TOKEN")
    url = valores.get("API_URL")
    if not token:
        if url:
            raise ConfigInvalida("API_URL sem API_TOKEN")
        return None
    return ConfigClienteAPI(
        url=_url_api(url or API_URL_PADRAO), token=_token_forte(token)
    )

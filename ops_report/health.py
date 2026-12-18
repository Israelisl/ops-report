import argparse
import json
import logging
import math
import os
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

from ops_report.arquivos import ArquivoRecusado, gravacao_atomica, sem_bloquear
from ops_report.config import (
    CAMINHO_ENV,
    ConfigInvalida,
    ConfigSMTP,
    LimitesHealth,
    carregar_health,
    carregar_smtp,
)
from ops_report.mailer import enviar, montar_mensagem

logger = logging.getLogger(__name__)

# Caminho fixo: o disco medido nunca vem de dado externo.
DISCO = Path("/")
# Com intervalo, cpu_percent mede o uso nesse período; sem ele, compara com a
# chamada anterior, e a primeira chamada do processo sempre devolve 0.0.
INTERVALO_CPU = 1.0
INTERVALO_ALERTA = 3600
MAX_BYTES_ESTADO = 4096
CAMINHO_ESTADO = Path(__file__).resolve().parent.parent / "data" / "health_estado.json"
NOMES = ("cpu", "memoria", "disco")


@dataclass(frozen=True)
class Saude:
    estado: str
    cpu: float
    memoria: float
    disco_livre: float
    alertas: tuple[str, ...]


def avaliar(
    cpu: float, memoria: float, disco_livre: float, limites: LimitesHealth
) -> Saude:
    """Alerta só quando o valor passa do limite; igual ao limite ainda é ok."""
    ultrapassou = {
        "cpu": cpu > limites.cpu_max,
        "memoria": memoria > limites.memoria_max,
        "disco": disco_livre < limites.disco_livre_min,
    }
    alertas = tuple(nome for nome in NOMES if ultrapassou[nome])
    return Saude(
        estado="alerta" if alertas else "ok",
        cpu=cpu,
        memoria=memoria,
        disco_livre=disco_livre,
        alertas=alertas,
    )


def medir(limites: LimitesHealth) -> Saude:
    """CPU no intervalo, memória em uso e espaço livre do disco fixo."""
    cpu = psutil.cpu_percent(interval=INTERVALO_CPU)
    memoria = psutil.virtual_memory().percent
    disco_livre = 100.0 - psutil.disk_usage(str(DISCO)).percent
    return avaliar(cpu, memoria, disco_livre, limites)


def _ler_estado(caminho: Path, agora: float) -> tuple[tuple[str, ...], float] | None:
    """Último alerta enviado, ou None se não houver estado confiável.

    Qualquer problema vira None, e o alerta sai: um estado adulterado não
    consegue silenciar alertas. O aviso cita o motivo, nunca o conteúdo.
    """
    try:
        with open(caminho, "rb", opener=sem_bloquear) as arquivo:
            info = os.fstat(arquivo.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ArquivoRecusado("não é um arquivo comum")
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ArquivoRecusado("dono ou permissão fora de 0600")
            conteudo = arquivo.read(MAX_BYTES_ESTADO + 1)
        if len(conteudo) > MAX_BYTES_ESTADO:
            raise ArquivoRecusado(f"acima de {MAX_BYTES_ESTADO} bytes")
        dados = json.loads(conteudo.decode("utf-8"))
        alertas = dados["alertas"]
        enviado_em = dados["enviado_em"]
        if not (
            isinstance(alertas, list)
            and all(nome in NOMES for nome in alertas)
            and type(enviado_em) in (int, float)
            and math.isfinite(enviado_em)
            and enviado_em <= agora
        ):
            raise ArquivoRecusado("conteúdo fora do formato")
    except FileNotFoundError:
        return None
    except ArquivoRecusado as erro:
        logger.warning("estado do health check ignorado: %s", erro)
        return None
    except (OSError, ValueError, KeyError, TypeError) as erro:
        logger.warning("estado do health check ignorado: %s", type(erro).__name__)
        return None
    return tuple(alertas), float(enviado_em)


def _gravar_estado(caminho: Path, alertas: tuple[str, ...], agora: float) -> None:
    try:
        caminho.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with gravacao_atomica(caminho) as arquivo:
            arquivo.write(
                json.dumps({"alertas": list(alertas), "enviado_em": agora}).encode()
            )
    except OSError as erro:
        logger.warning("estado do health check não gravado: %s", type(erro).__name__)


def _corpo(saude: Saude, limites: LimitesHealth) -> str:
    linhas = [
        ("CPU", "cpu", saude.cpu, f"limite {limites.cpu_max:.1f}%"),
        ("Memória", "memoria", saude.memoria, f"limite {limites.memoria_max:.1f}%"),
        (
            "Disco livre",
            "disco",
            saude.disco_livre,
            f"mínimo {limites.disco_livre_min:.1f}%",
        ),
    ]
    texto = ["Health check da máquina passou do limite.", ""]
    for rotulo, nome, valor, limite in linhas:
        marca = "  ALERTA" if nome in saude.alertas else ""
        texto.append(f"{rotulo}: {valor:.1f}% ({limite}){marca}")
    return "\n".join(texto) + "\n"


def alertar(
    saude: Saude,
    limites: LimitesHealth,
    config: ConfigSMTP,
    caminho_estado: Path,
    *,
    agora: Callable[[], float] = time.time,
    esperar: Callable[[float], None] = time.sleep,
) -> bool:
    """Envia o alerta, salvo se o mesmo alerta saiu há menos de INTERVALO_ALERTA.

    O estado só é gravado depois de um envio bem-sucedido, para que uma falha
    no e-mail seja tentada de novo na próxima execução. Nunca levanta.
    """
    if not saude.alertas:
        return False
    instante = agora()
    anterior = _ler_estado(caminho_estado, instante)
    if anterior is not None:
        alertas, enviado_em = anterior
        if alertas == saude.alertas and instante - enviado_em < INTERVALO_ALERTA:
            logger.info("alerta repetido dentro do intervalo; e-mail não enviado")
            return False
    assunto = "ops-report: alerta de saúde (" + ", ".join(saude.alertas) + ")"
    mensagem = montar_mensagem(config, assunto, _corpo(saude, limites))
    if not enviar(config, mensagem, esperar=esperar):
        return False
    _gravar_estado(caminho_estado, saude.alertas, instante)
    return True


def verificar(
    limites: LimitesHealth,
    config: ConfigSMTP,
    caminho_estado: Path = CAMINHO_ESTADO,
    *,
    agora: Callable[[], float] = time.time,
    esperar: Callable[[float], None] = time.sleep,
) -> Saude:
    """Mede, registra o estado no log e alerta por e-mail se preciso."""
    saude = medir(limites)
    logger.info(
        "health %s: cpu %.1f%%, memória %.1f%%, disco livre %.1f%%",
        saude.estado,
        saude.cpu,
        saude.memoria,
        saude.disco_livre,
    )
    alertar(saude, limites, config, caminho_estado, agora=agora, esperar=esperar)
    return saude


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Health check da máquina")
    parser.add_argument("--env", type=Path, default=CAMINHO_ENV, help="arquivo .env")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        limites = carregar_health(args.env)
        config = carregar_smtp(args.env)
    except ConfigInvalida as erro:
        print(f"configuração inválida: {erro}", file=sys.stderr)
        return 2
    saude = verificar(limites, config)
    return 0 if saude.estado == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

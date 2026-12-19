"""Validação do relatório recebido em POST /v1/reports.

Confere tipo, tamanho e campos de tudo; campo desconhecido, faltando ou fora
do limite recusa o relatório inteiro com motivo constante. Texto livre volta
com os caracteres invisíveis trocados por escape (texto_visivel).
"""

import re
from datetime import datetime

from ops_report.health import NOMES
from ops_report.models import (
    ARQUIVO_CSV,
    FORMATO_HORARIO_UTC,
    RUN_ID,
    STATUS_EXECUCAO,
    TAMANHO_VALOR_REJEICAO,
    texto_visivel,
)
from ops_report.web.db import CONTAGENS

MAX_AVISOS = 50
MAX_TEXTO = 200
MAX_CAMPO = 64
MAX_INTEIRO = 10_000_000
# A CLI manda no máximo estas rejeições; as contagens guardam o total real.
MAX_REJEICOES = 1000
HORARIO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
ESTADOS_HEALTH = ("ok", "alerta", "falha")

CAMPOS = {
    "run_id",
    "arquivo",
    "inicio",
    "fim",
    "status",
    "contagens",
    "avisos",
    "health",
    "rejeicoes",
}
CAMPOS_REJEICAO = {"linha", "campo", "valor", "motivo"}
CAMPOS_HEALTH = {
    "estado",
    "cpu",
    "memoria",
    "disco_livre",
    "alertas",
    "falha",
    "alerta_nao_enviado",
}


class RelatorioInvalido(Exception):
    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def _objeto(valor: object, campos: set[str], motivo: str) -> dict:
    if not isinstance(valor, dict) or set(valor) != campos:
        raise RelatorioInvalido(motivo)
    return valor


def _inteiro(valor: object, motivo: str) -> int:
    if type(valor) is not int or not 0 <= valor <= MAX_INTEIRO:
        raise RelatorioInvalido(motivo)
    return valor


def _texto(valor: object, maximo: int, motivo: str) -> str:
    if not isinstance(valor, str) or len(valor) > maximo:
        raise RelatorioInvalido(motivo)
    return texto_visivel(valor)[:maximo]


def _horario(valor: object, motivo: str) -> datetime:
    if not isinstance(valor, str) or not HORARIO.fullmatch(valor):
        raise RelatorioInvalido(motivo)
    try:
        return datetime.strptime(valor, FORMATO_HORARIO_UTC)
    except ValueError:
        raise RelatorioInvalido(motivo) from None


def _percentual(valor: object) -> float:
    # A faixa já recusa NaN e infinito; math.isfinite levantaria OverflowError
    # com um inteiro que não cabe em float.
    if type(valor) not in (int, float) or not 0 <= valor <= 100:
        raise RelatorioInvalido("health inválido")
    return valor


def _health(valor: object) -> dict | None:
    if valor is None:
        return None
    health = _objeto(valor, CAMPOS_HEALTH, "health inválido")
    alertas = health["alertas"]
    if (
        health["estado"] not in ESTADOS_HEALTH
        or not isinstance(alertas, list)
        or len(alertas) != len(set(map(str, alertas)))
        or not all(isinstance(a, str) and a in NOMES for a in alertas)
        or type(health["alerta_nao_enviado"]) is not bool
    ):
        raise RelatorioInvalido("health inválido")
    falha = health["falha"]
    return {
        "estado": health["estado"],
        "cpu": _percentual(health["cpu"]),
        "memoria": _percentual(health["memoria"]),
        "disco_livre": _percentual(health["disco_livre"]),
        "alertas": list(alertas),
        "falha": None if falha is None else _texto(falha, MAX_TEXTO, "health inválido"),
        "alerta_nao_enviado": health["alerta_nao_enviado"],
    }


def _rejeicao(valor: object) -> dict:
    rejeicao = _objeto(valor, CAMPOS_REJEICAO, "rejeição inválida")
    return {
        "linha": _inteiro(rejeicao["linha"], "rejeição inválida"),
        "campo": _texto(rejeicao["campo"], MAX_CAMPO, "rejeição inválida"),
        "valor": _texto(rejeicao["valor"], TAMANHO_VALOR_REJEICAO, "rejeição inválida"),
        "motivo": _texto(rejeicao["motivo"], MAX_TEXTO, "rejeição inválida"),
    }


def _arquivo(valor: object) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str) or not ARQUIVO_CSV.fullmatch(valor):
        raise RelatorioInvalido("arquivo inválido")
    return valor


def validar_relatorio(dados: object) -> dict:
    """Devolve o relatório pronto para o banco ou levanta RelatorioInvalido.

    "arquivo" pode faltar: um cliente anterior ao campo continua aceito.
    """
    if isinstance(dados, dict):
        dados = {"arquivo": None} | dados
    relatorio = _objeto(dados, CAMPOS, "campos do relatório inválidos")
    run_id = relatorio["run_id"]
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise RelatorioInvalido("run_id inválido")
    inicio = _horario(relatorio["inicio"], "inicio inválido")
    if _horario(relatorio["fim"], "fim inválido") < inicio:
        raise RelatorioInvalido("fim antes do inicio")
    status = relatorio["status"]
    if not isinstance(status, str) or status not in STATUS_EXECUCAO:
        raise RelatorioInvalido("status inválido")
    contagens = _objeto(relatorio["contagens"], set(CONTAGENS), "contagens inválidas")
    avisos = relatorio["avisos"]
    if not isinstance(avisos, list) or len(avisos) > MAX_AVISOS:
        raise RelatorioInvalido("avisos inválidos")
    rejeicoes = relatorio["rejeicoes"]
    if not isinstance(rejeicoes, list) or len(rejeicoes) > MAX_REJEICOES:
        raise RelatorioInvalido("rejeições inválidas")
    return {
        "run_id": run_id,
        "arquivo": _arquivo(relatorio["arquivo"]),
        "inicio": relatorio["inicio"],
        "fim": relatorio["fim"],
        "status": status,
        "contagens": {
            nome: _inteiro(contagens[nome], "contagens inválidas") for nome in CONTAGENS
        },
        "avisos": [_texto(a, MAX_TEXTO, "avisos inválidos") for a in avisos],
        "health": _health(relatorio["health"]),
        "rejeicoes": [_rejeicao(r) for r in rejeicoes],
    }

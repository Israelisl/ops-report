import logging
import re
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import TextIO

from ops_report.arquivos import ArquivoRecusado, abrir_arquivo_comum

logger = logging.getLogger(__name__)

NIVEIS = ("INFO", "WARNING", "ERROR")
MAX_BYTES_LOG = 5 * 1024 * 1024
MAX_AMOSTRAS = 5
TAMANHO_AMOSTRA = 200
TAMANHO_MAXIMO_LINHA = 500
TAMANHO_MAXIMO_TIPO = 60
TIPO_OUTROS = "outros"
# Um log hostil pode ter um tipo de erro diferente por linha. Na leitura, a
# partir de MAX_TIPOS_DISTINTOS um tipo novo conta em "outros" (memória
# limitada); no resumo ficam os MAX_TIPOS_ERRO mais frequentes mais "outros".
MAX_TIPOS_ERRO = 20
MAX_TIPOS_DISTINTOS = 1000
FORMATO_HORARIO = "%Y-%m-%d %H:%M:%S"

# Espelha o f-string de generator.criar_log: "{horario:FORMATO_HORARIO} {nivel} {mensagem}".
# A mensagem aceita qualquer texto sem caractere de controle.
# Os regex não têm repetição dentro de repetição e todo grupo tem teto de
# tamanho: com fullmatch, o retrocesso fica linear mesmo em linha hostil.
LINHA = re.compile(
    r"(?P<data>[0-9]{4}-[0-9]{2}-[0-9]{2})"
    r" (?P<hora>[0-9]{2}:[0-9]{2}:[0-9]{2})"
    rf" (?P<nivel>{'|'.join(NIVEIS)})"
    rf" (?P<mensagem>[^\x00-\x1f\x7f-\x9f]{{0,{TAMANHO_MAXIMO_LINHA}}}"
    r"[^\s\x00-\x1f\x7f-\x9f])"
)
# Nas mensagens de erro do gerador, o tipo vem antes de ": ", só com letras e
# espaços simples (ex.: "Falha na balança: sem resposta da balança 2"). O
# espaço duplo é recusado em tipo_erro, para o regex não precisar de grupo
# repetido.
_LETRA = r"[^\W\d_]"
_LETRA_OU_ESPACO = r"[^\W\d_]|[ ]"
TIPO_ERRO = re.compile(
    rf"(?P<tipo>{_LETRA}(?:{_LETRA_OU_ESPACO}){{0,{TAMANHO_MAXIMO_TIPO - 2}}}{_LETRA}"
    rf"|{_LETRA}): .{{1,{TAMANHO_MAXIMO_LINHA}}}"
)


def interpretar_linha(linha: str) -> dict[str, str] | None:
    """Devolve data, hora, nível e mensagem, ou None se a linha fugir do formato."""
    if len(linha) > TAMANHO_MAXIMO_LINHA:
        return None
    encontrado = LINHA.fullmatch(linha)
    if not encontrado:
        return None
    # strptime e não fromisoformat: este aceita "24:00:00" como meia-noite seguinte.
    try:
        datetime.strptime(f"{encontrado['data']} {encontrado['hora']}", FORMATO_HORARIO)
    except ValueError:
        return None
    return encontrado.groupdict()


def tipo_erro(mensagem: str) -> str:
    encontrado = TIPO_ERRO.fullmatch(mensagem)
    if not encontrado or "  " in encontrado["tipo"]:
        return TIPO_OUTROS
    return encontrado["tipo"]


def _resumo_vazio(falha: str | None = None) -> dict:
    return {
        "linhas": 0,
        "por_nivel": dict.fromkeys(NIVEIS, 0),
        "erros_por_tipo": {},
        "erros_por_hora": {},
        "fora_do_padrao": 0,
        "amostras_fora_do_padrao": [],
        "falha": falha,
    }


def _falha(motivo: str) -> dict:
    logger.error("análise do log: %s", motivo)
    return _resumo_vazio(motivo)


def _contar_tipo(por_tipo: Counter[str], tipo: str) -> None:
    if tipo not in por_tipo and len(por_tipo) >= MAX_TIPOS_DISTINTOS:
        tipo = TIPO_OUTROS
    por_tipo[tipo] += 1


def _resumir_tipos(por_tipo: Counter[str]) -> dict[str, int]:
    """Os MAX_TIPOS_ERRO mais frequentes; o resto soma em "outros", sem perda."""
    principais = dict(por_tipo.most_common(MAX_TIPOS_ERRO))
    resto = por_tipo.total() - sum(principais.values())
    if resto:
        principais[TIPO_OUTROS] = principais.get(TIPO_OUTROS, 0) + resto
    return principais


class _LogCresceu(Exception):
    pass


def _linhas_limitadas(arquivo: TextIO) -> Iterator[str]:
    """Lê cada linha com teto de caracteres, sem nunca carregá-la inteira.

    Uma linha maior que o teto sai cortada (e por isso fica fora do padrão), e o
    resto dela é lido em pedaços e descartado, sem virar linhas novas. O total
    lido também tem teto, para o caso de o arquivo crescer depois do fstat:
    cada byte vira no máximo um caractere, então contar caracteres basta.
    """
    limite = TAMANHO_MAXIMO_LINHA + 1
    lidos = 0

    def ler() -> str:
        nonlocal lidos
        pedaco = arquivo.readline(limite)
        lidos += len(pedaco)
        if lidos > MAX_BYTES_LOG:
            raise _LogCresceu
        return pedaco

    while linha := ler():
        yield linha
        resto = linha
        while not resto.endswith("\n") and len(resto) == limite:
            resto = ler()


def analisar_log(caminho: Path) -> dict:
    """Lê o log linha a linha e devolve o resumo para o relatório.

    Linha fora do padrão é contada e amostrada sem interromper a leitura. Arquivo
    ausente, ilegível, que não é arquivo comum ou grande demais não levanta
    exceção: vira o campo "falha" de um resumo zerado, porque o log é só uma
    parte do relatório.
    """
    try:
        resumo = _resumo_vazio()
        por_tipo: Counter[str] = Counter()
        por_hora: Counter[str] = Counter()
        # errors="replace": um byte inválido vira U+FFFD só naquela linha.
        with abrir_arquivo_comum(caminho, MAX_BYTES_LOG, errors="replace") as arquivo:
            for numero, linha in enumerate(_linhas_limitadas(arquivo), start=1):
                linha = linha.rstrip("\r\n")
                if not linha:
                    continue
                resumo["linhas"] += 1
                registro = interpretar_linha(linha)
                if registro is None:
                    resumo["fora_do_padrao"] += 1
                    if len(resumo["amostras_fora_do_padrao"]) < MAX_AMOSTRAS:
                        # %r: caractere de controle (ex.: escape ANSI) vira texto
                        # visível em vez de agir no terminal ou no PDF.
                        resumo["amostras_fora_do_padrao"].append(
                            {"linha": numero, "texto": "%r" % linha[:TAMANHO_AMOSTRA]}
                        )
                    continue
                resumo["por_nivel"][registro["nivel"]] += 1
                if registro["nivel"] == "ERROR":
                    _contar_tipo(por_tipo, tipo_erro(registro["mensagem"]))
                    por_hora[registro["hora"][:2]] += 1
    except ArquivoRecusado as erro:
        return _falha(f"log {erro.motivo}")
    except _LogCresceu:
        return _falha(f"log passou de {MAX_BYTES_LOG} bytes durante a leitura")
    except FileNotFoundError:
        return _falha("arquivo de log não encontrado")
    except OSError as erro:
        return _falha(f"arquivo de log ilegível: {type(erro).__name__}")

    resumo["erros_por_tipo"] = _resumir_tipos(por_tipo)
    resumo["erros_por_hora"] = dict(sorted(por_hora.items()))
    if resumo["fora_do_padrao"]:
        logger.warning("log com %d linha(s) fora do padrão", resumo["fora_do_padrao"])
    return resumo

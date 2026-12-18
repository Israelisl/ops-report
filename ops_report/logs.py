import re
from datetime import datetime

NIVEIS = ("INFO", "WARNING", "ERROR")
TAMANHO_MAXIMO_LINHA = 500
TIPO_OUTROS = "outros"
FORMATO_HORARIO = "%Y-%m-%d %H:%M:%S"

# Espelha o f-string de generator.criar_log: "{horario:FORMATO_HORARIO} {nivel} {mensagem}".
# A mensagem aceita qualquer texto sem caractere de controle.
LINHA = re.compile(
    r"(?P<data>[0-9]{4}-[0-9]{2}-[0-9]{2})"
    r" (?P<hora>[0-9]{2}:[0-9]{2}:[0-9]{2})"
    rf" (?P<nivel>{'|'.join(NIVEIS)})"
    r" (?P<mensagem>[^\x00-\x1f\x7f-\x9f]*[^\s\x00-\x1f\x7f-\x9f])"
)
# Nas mensagens de erro do gerador, o tipo vem antes de ": ", só com letras e
# espaços simples (ex.: "Falha na balança: sem resposta da balança 2").
_LETRA = r"[^\W\d_]"
TIPO_ERRO = re.compile(rf"(?P<tipo>{_LETRA}+(?: {_LETRA}+)*): .+")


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
    return encontrado["tipo"] if encontrado else TIPO_OUTROS

import re
from datetime import date
from decimal import Decimal

from ops_report.models import STATUS_PERMITIDOS, Entrega, Rejeicao

TAMANHO_VALOR_REJEICAO = 200

# Teto contra campo gigante, checado antes de qualquer regex. O formato exato de
# cada campo fica com a regex.
TAMANHO_MAXIMO = {
    "id": 40,
    "data": 40,
    "placa": 40,
    "motorista": 60,
    "origem": 60,
    "destino": 60,
    "nf": 40,
    "peso_kg": 40,
    "valor_frete": 40,
    "status": 40,
    "foto_comprovante": 100,
}

ID = re.compile(r"[1-9][0-9]{0,8}")
DATA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
PLACA_ANTIGA = re.compile(r"[A-Z]{3}[0-9]{4}")
PLACA_MERCOSUL = re.compile(r"[A-Z]{3}[0-9][A-Z][0-9]{2}")
NF = re.compile(r"[0-9]{9}")
NUMERO = re.compile(r"-?[0-9]{1,10}\.[0-9]{2}")
STATUS = re.compile(r"[a-z_]{1,20}")
FOTO = re.compile(r"[A-Za-z0-9_-]{1,63}\.(?:jpg|jpeg|png)")
# Letra é qualquer caractere de palavra que não seja dígito nem "_", o que inclui
# as acentuadas. Entre duas palavras vem um separador: ".", "'", "-", " " ou ". ".
_LETRA = r"[^\W\d_]"
MOTORISTA = re.compile(rf"{_LETRA}+(?:(?:[.'-]|\.? ){_LETRA}+)*\.?")
CONTROLE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _data_existe(valor: str) -> bool:
    try:
        date.fromisoformat(valor)
    except ValueError:
        return False
    return True


def _formato_valido(campo: str, valor: str) -> bool:
    match campo:
        case "id":
            return bool(ID.fullmatch(valor))
        case "data":
            return bool(DATA.fullmatch(valor)) and _data_existe(valor)
        case "placa":
            return bool(
                PLACA_ANTIGA.fullmatch(valor) or PLACA_MERCOSUL.fullmatch(valor)
            )
        case "motorista":
            return len(valor) >= 2 and bool(MOTORISTA.fullmatch(valor))
        case "origem" | "destino":
            return bool(valor.strip())
        case "nf":
            return bool(NF.fullmatch(valor))
        case "peso_kg" | "valor_frete":
            return bool(NUMERO.fullmatch(valor))
        case "status":
            return bool(STATUS.fullmatch(valor))
        case "foto_comprovante":
            return valor == "" or bool(FOTO.fullmatch(valor))
        case _:
            raise ValueError(f"campo desconhecido: {campo}")


def checar_campo(campo: str, valor: str) -> str | None:
    """Devolve o motivo da rejeição sintática, ou None se o campo for válido."""
    if len(valor) > TAMANHO_MAXIMO[campo]:
        return f"tamanho acima de {TAMANHO_MAXIMO[campo]}"
    if CONTROLE.search(valor):
        return "caractere de controle"
    if not _formato_valido(campo, valor):
        return "formato inválido"
    return None


def validar_sintaxe(linha: int, registro: dict[str, str]) -> list[Rejeicao]:
    rejeicoes = []
    for campo, valor in registro.items():
        motivo = checar_campo(campo, valor)
        if motivo:
            valor_guardado = valor[:TAMANHO_VALOR_REJEICAO]
            rejeicoes.append(Rejeicao(linha, campo, valor_guardado, motivo))
    return rejeicoes


def converter(registro: dict[str, str]) -> Entrega:
    """Converte um registro que já passou pela validação sintática."""
    return Entrega(
        id=int(registro["id"]),
        data=date.fromisoformat(registro["data"]),
        placa=registro["placa"],
        motorista=registro["motorista"],
        origem=registro["origem"],
        destino=registro["destino"],
        nf=registro["nf"],
        peso_kg=Decimal(registro["peso_kg"]),
        valor_frete=Decimal(registro["valor_frete"]),
        status=registro["status"],
        foto_comprovante=registro["foto_comprovante"],
    )


def validar_semantica(linha: int, entrega: Entrega, hoje: date) -> list[Rejeicao]:
    regras = (
        ("peso_kg", entrega.peso_kg > 0, "deve ser maior que zero"),
        ("valor_frete", entrega.valor_frete > 0, "deve ser maior que zero"),
        ("data", entrega.data <= hoje, "data futura"),
        ("status", entrega.status in STATUS_PERMITIDOS, "status não permitido"),
    )
    return [
        Rejeicao(linha, campo, str(getattr(entrega, campo)), motivo)
        for campo, valido, motivo in regras
        if not valido
    ]


def validar_negocio(
    linha: int, entrega: Entrega, nfs_vistas: set[str]
) -> list[Rejeicao]:
    rejeicoes = []
    if entrega.nf in nfs_vistas:
        rejeicoes.append(Rejeicao(linha, "nf", entrega.nf, "NF duplicada no lote"))
    if entrega.status == "entregue" and not entrega.foto_comprovante:
        rejeicoes.append(
            Rejeicao(linha, "foto_comprovante", "", "foto obrigatória para entregue")
        )
    return rejeicoes

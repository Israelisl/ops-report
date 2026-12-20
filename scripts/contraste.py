"""Confere o contraste das cores do painel nos três caminhos de tema.

Claro e Escuro vêm do botão (data-tema no <html>, que fixa o color-scheme);
Sistema é a página sem escolha salva, que segue o navegador, e por isso é
conferido nas duas cores.

Lê os tokens de painel.css: primitivos (--nome: #RRGGBB) e semânticos
(--cor-*: light-dark(var(--claro), var(--escuro))). Cada par de PARES precisa
de 4,5:1 (texto, selos e filtros) ou 3:1 (foco, bordas e partes da barra de
proporção), pela fórmula da WCAG 2. Também confere que as regras não usam cor literal nem primitivo.

Uso: python -m scripts.contraste [caminho/do/painel.css]
Sai com 1 se algum par reprovar ou os tokens estiverem fora do formato.
"""

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from ops_report.arquivos import ler_arquivo_comum

CSS_PAINEL = (
    Path(__file__).resolve().parent.parent
    / "ops_report"
    / "web"
    / "static"
    / "css"
    / "painel.css"
)
MAX_CSS = 256 * 1024
TEXTO = 4.5
NAO_TEXTO = 3.0
ESTADOS = ("sucesso", "neutro", "alerta", "erro")
PARES = (
    ("cor-texto", "cor-fundo", TEXTO, "texto"),
    ("cor-texto-secundario", "cor-fundo", TEXTO, "texto secundário"),
    ("cor-acento", "cor-fundo", TEXTO, "marcador da página atual"),
    ("cor-foco", "cor-fundo", NAO_TEXTO, "foco"),
    # Borda de tabela, resumo, filtros e barra, sobre a página e a linha.
    ("cor-borda", "cor-fundo", NAO_TEXTO, "borda"),
    ("cor-borda", "cor-linha-hover", NAO_TEXTO, "borda na linha em foco"),
    # Linha da lista sob o ponteiro ou com foco: texto, run_id e "Abrir",
    # e o contorno do foco desenhado por dentro da linha.
    ("cor-texto", "cor-linha-hover", TEXTO, "texto na linha em foco"),
    (
        "cor-texto-secundario",
        "cor-linha-hover",
        TEXTO,
        "texto secundário na linha em foco",
    ),
    ("cor-foco", "cor-linha-hover", NAO_TEXTO, "foco na linha"),
    # Ocre: barras do gráfico, parte rejeitada da barra e ponto de status.
    ("cor-ocre", "cor-fundo", NAO_TEXTO, "ocre"),
    ("cor-ocre", "cor-linha-hover", NAO_TEXTO, "ocre na linha em foco"),
    ("cor-alerta-texto", "cor-fundo", TEXTO, "variação do resumo"),
    # Filtro atual: texto e fundo invertidos.
    ("cor-fundo", "cor-texto", TEXTO, "filtro atual"),
    *(
        par
        for estado in ESTADOS
        for par in (
            (f"cor-{estado}-texto", f"cor-{estado}-fundo", TEXTO, f"selo {estado}"),
            # A borda do selo usa a cor do texto, sobre o fundo da página.
            (f"cor-{estado}-texto", "cor-fundo", NAO_TEXTO, f"borda do selo {estado}"),
            # Parte da barra de proporção, sobre a linha.
            (
                f"cor-{estado}-texto",
                "cor-linha-hover",
                NAO_TEXTO,
                f"barra {estado} na linha em foco",
            ),
        )
    ),
)
# Caminho de tema -> (seletor, color-scheme exigido, cores que ele pode mostrar).
CAMINHOS = {
    "sistema": (":root", "light dark", ("claro", "escuro")),
    "claro": (':root[data-tema="claro"]', "light", ("claro",)),
    "escuro": (':root[data-tema="escuro"]', "dark", ("escuro",)),
}
# Faixas de matiz reservadas aos estados: o acento nunca cai nelas.
VERMELHO = (340.0, 20.0)
AMBAR = (20.0, 65.0)
VERDE = (65.0, 170.0)

COMENTARIO = re.compile(r"/\*.*?\*/", re.DOTALL)
PRIMITIVO = re.compile(r"--([a-z0-9-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*;")
SEMANTICO = re.compile(
    r"--([a-z0-9-]+)\s*:\s*light-dark\(\s*var\(--([a-z0-9-]+)\)\s*,"
    r"\s*var\(--([a-z0-9-]+)\)\s*\)\s*;"
)
COMPONENTE = re.compile(r"--([a-z0-9-]+)\s*:\s*var\(--([a-z0-9-]+)\)\s*;")
USO_DE_TOKEN = re.compile(r"var\(--([a-z0-9-]+)\)")
BLOCO = re.compile(r"([^{};]+)\{([^{}]*)\}")
ESQUEMA = re.compile(r"(?<![\w-])color-scheme\s*:\s*([a-z ]+?)\s*;")
VALOR = re.compile(r":\s*([^;{}]+);")
COR_LITERAL = re.compile(
    r"#[0-9A-Fa-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(",
    re.IGNORECASE,
)


class TokensInvalidos(Exception):
    pass


@dataclass(frozen=True)
class Resultado:
    caminho: str
    tema: str
    frente: str
    fundo: str
    razao: float
    minimo: float
    uso: str

    @property
    def passou(self) -> bool:
        return self.razao >= self.minimo


def _canais(cor: str) -> tuple[float, float, float]:
    cor = cor.lstrip("#")
    return tuple(int(cor[i : i + 2], 16) / 255 for i in (0, 2, 4))


def _luminancia(cor: str) -> float:
    lineares = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in _canais(cor)
    ]
    return 0.2126 * lineares[0] + 0.7152 * lineares[1] + 0.0722 * lineares[2]


def razao(a: str, b: str) -> float:
    clara, escura = sorted((_luminancia(a), _luminancia(b)), reverse=True)
    return (clara + 0.05) / (escura + 0.05)


def matiz(cor: str) -> float:
    r, g, b = _canais(cor)
    maior, menor = max(r, g, b), min(r, g, b)
    if maior == menor:
        return 0.0
    delta = maior - menor
    if maior == r:
        valor = ((g - b) / delta) % 6
    elif maior == g:
        valor = (b - r) / delta + 2
    else:
        valor = (r - g) / delta + 4
    return valor * 60.0


def acento_permitido(cor: str) -> bool:
    h = matiz(cor)
    return not (
        h >= VERMELHO[0]
        or h < VERMELHO[1]
        or AMBAR[0] <= h < AMBAR[1]
        or VERDE[0] <= h < VERDE[1]
    )


def ler_css(caminho: Path) -> str:
    return ler_arquivo_comum(caminho, MAX_CSS).decode("utf-8")


def _partes(css: str) -> tuple[str, str]:
    """Separa o bloco :root (tokens) do resto (regras)."""
    css = COMENTARIO.sub("", css)
    inicio = css.find(":root")
    if inicio < 0:
        raise TokensInvalidos("falta o bloco :root com os tokens")
    abre = css.index("{", inicio)
    fecha = css.index("}", abre)
    return css[abre + 1 : fecha], css[:inicio] + css[fecha + 1 :]


def temas(css: str) -> dict[str, dict[str, str]]:
    raiz, _ = _partes(css)
    primitivos = dict(PRIMITIVO.findall(raiz))
    resultado: dict[str, dict[str, str]] = {"claro": {}, "escuro": {}}
    for nome, claro, escuro in SEMANTICO.findall(raiz):
        for tema, primitivo in (("claro", claro), ("escuro", escuro)):
            if primitivo not in primitivos:
                raise TokensInvalidos(
                    f"--{nome} usa primitivo inexistente --{primitivo}"
                )
            resultado[tema][nome] = primitivos[primitivo].upper()
    return resultado


def caminhos(css: str) -> list[tuple[str, str]]:
    """Pares (caminho, cores) depois de conferir o color-scheme de cada um.

    O bloco de Claro e de Escuro só pode fixar o color-scheme: um token
    redefinido ali escaparia da conferência.
    """
    blocos = {
        " ".join(seletor.split()): declaracoes
        for seletor, declaracoes in BLOCO.findall(COMENTARIO.sub("", css))
    }
    resultado = []
    for caminho, (seletor, esquema, cores) in CAMINHOS.items():
        declaracoes = blocos.get(seletor, "")
        if ESQUEMA.findall(declaracoes) != [esquema]:
            raise TokensInvalidos(f"{seletor} precisa de color-scheme: {esquema}")
        if caminho != "sistema" and ESQUEMA.sub("", declaracoes).strip():
            raise TokensInvalidos(f"{seletor} só pode ter color-scheme")
        resultado += [(caminho, cor) for cor in cores]
    return resultado


def conferir(css: str, pares=PARES) -> list[Resultado]:
    resultados = []
    cores_do_tema = temas(css)
    for caminho, tema in caminhos(css):
        cores = cores_do_tema[tema]
        for frente, fundo, minimo, uso in pares:
            if frente not in cores or fundo not in cores:
                raise TokensInvalidos(f"par sem token: --{frente} sobre --{fundo}")
            resultados.append(
                Resultado(
                    caminho,
                    tema,
                    frente,
                    fundo,
                    razao(cores[frente], cores[fundo]),
                    minimo,
                    uso,
                )
            )
    return resultados


def violacoes_de_tokens(css: str) -> list[str]:
    """Regras sem cor literal nem primitivo; componente só aponta semântico."""
    raiz, regras = _partes(css)
    primitivos = {nome for nome, _ in PRIMITIVO.findall(raiz)}
    semanticos = {nome for nome, _, _ in SEMANTICO.findall(raiz)}
    achados = []
    for nome, alvo in COMPONENTE.findall(raiz):
        if alvo not in semanticos:
            achados.append(f"token de componente --{nome} não usa semântico")
    for nome in sorted(set(USO_DE_TOKEN.findall(regras)) & primitivos):
        achados.append(f"primitivo fora dos tokens: --{nome}")
    for valor in VALOR.findall(regras):
        if COR_LITERAL.search(valor):
            achados.append(f"cor literal numa regra: {valor.strip()}")
    return achados


def main(argv: list[str]) -> int:
    caminho = Path(argv[0]) if argv else CSS_PAINEL
    try:
        css = ler_css(caminho)
        resultados = conferir(css)
        violacoes = violacoes_de_tokens(css)
        cores = temas(css)
    except (OSError, UnicodeDecodeError, TokensInvalidos, ValueError) as erro:
        print(f"tokens inválidos: {type(erro).__name__}: {erro}")
        return 1
    for r in resultados:
        marca = "ok " if r.passou else "FALHA"
        print(
            f"{marca} {r.caminho:<7} {r.tema:<6} {r.razao:5.2f}:1 (mín. {r.minimo}) "
            f"--{r.frente} sobre --{r.fundo} [{r.uso}]"
        )
    for tema, tokens in cores.items():
        if not acento_permitido(tokens.get("cor-acento", "#000000")):
            violacoes.append(f"acento do tema {tema} usa cor de estado")
    for violacao in violacoes:
        print(f"FALHA {violacao}")
    return 0 if all(r.passou for r in resultados) and not violacoes else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

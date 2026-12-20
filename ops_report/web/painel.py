"""Painel do histórico: HTML somente leitura sobre o banco da API.

Protegido por HTTP Basic (usuário fixo, senha do .env). O banco é aberto só por
db.conectar_leitura: nem um erro de código aqui consegue gravar. Todo texto do banco
veio do CSV e é dado não confiável: o valor rejeitado passa por exibir_valor, e
tudo sai pelo autoescape do Jinja.
"""

import base64
import binascii
import hashlib
import hmac
import logging
import re
import sqlite3
import threading
from datetime import UTC, datetime

import limits
from flask import Blueprint, Response, abort, g, render_template, request, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from ops_report.config import BANCO_DEMO, ConfigAPI
from ops_report.models import (
    FORMATO_HORARIO_UTC,
    RUN_ID,
    STATUS_AVISOS,
    STATUS_CONCLUIDO,
    STATUS_FALHA,
    STATUS_REJEICOES,
    VALOR_OCULTO,
    exibir_valor,
    texto_visivel,
)
from ops_report.report_pdf import MAX_REJEICOES_PDF, DadosHistorico, pdf_do_historico
from ops_report.web import db
from ops_report.web.relatorio import MAX_CAMPO, MAX_REJEICOES, MAX_TEXTO

logger = logging.getLogger(__name__)

USUARIO = "operador"
MAX_CABECALHO_BASIC = 1024
DESAFIO = 'Basic realm="ops-report painel", charset="UTF-8"'
MENSAGENS = {
    400: "Requisição inválida",
    401: "Acesso não autorizado",
    403: "Acesso só para o usuário que roda o programa",
    404: "Página não encontrada",
    405: "Método não permitido",
    429: "Muitas tentativas. Aguarde um minuto e tente de novo.",
    500: "Erro interno",
    503: "Já há um PDF em geração. Tente de novo em instantes.",
}
POR_PAGINA = 20
MAX_PAGINA = 100_000
PAGINA = re.compile(r"[0-9]{1,6}")
CODIGO_GRUPO = re.compile(r"[0-9a-f]{8}")
# Pelo valor gravado em STATUS_EXECUCAO, nunca pelo código de saída da CLI.
ROTULOS_STATUS = {
    STATUS_CONCLUIDO: "Concluído",
    STATUS_AVISOS: "Concluído com avisos",
    STATUS_REJEICOES: "Com rejeições",
    STATUS_FALHA: "Falha técnica",
}
STATUS_DESCONHECIDO = "Status desconhecido"
SEM_ARQUIVO = "Arquivo não informado"
# Classe do selo: verde, neutro (ícone de informação), âmbar e vermelho.
CLASSES_STATUS = {
    STATUS_CONCLUIDO: "sucesso",
    STATUS_AVISOS: "neutro",
    STATUS_REJEICOES: "alerta",
    STATUS_FALHA: "erro",
}
COMANDO_EXECUTAR = "python -m ops_report executar"
# Caminho relativo: o absoluto mostraria o usuário e a pasta da máquina.
COMANDOS_DEMO = (
    "python -m ops_report.web.demo\n"
    f"python -m ops_report.web --banco data/{BANCO_DEMO.name}"
)
# Execuções no gráfico e em cada lado da comparação.
JANELA = 30
# Gráfico: medidas do viewBox; o SVG estica até a largura da página.
PASSO_GRAFICO = 20
ALTURA_GRAFICO = 120
ESCALAS_GRAFICO = (5, 10, 25, 50, 100)
REJEICOES_POR_PAGINA = db.MAX_LIMITE
# Barra de proporção da lista: largura em px, inteira, calculada aqui (a CSP
# não deixa usar style=""; o SVG recebe width como atributo).
LARGURA_BARRA = 120
PARTES_BARRA = ("validas", "rejeitadas", "falhas")
# Teto por campo exibido, contado depois da troca dos invisíveis por \uXXXX.
MAX_EXIBIDO = 200


def ler_basic(cabecalho: str | None) -> tuple[bytes, bytes] | None:
    """Usuário e senha do "Authorization: Basic ..."; None se fora do formato.

    Lido aqui e não por request.authorization: o Werkzeug levanta ValueError
    com caractere fora do ASCII no cabeçalho, o que viraria 500.
    """
    if not cabecalho or len(cabecalho) > MAX_CABECALHO_BASIC:
        return None
    esquema, _, codificado = cabecalho.partition(" ")
    codificado = codificado.strip()
    if esquema.lower() != "basic" or not codificado.isascii():
        return None
    try:
        par = base64.b64decode(codificado, validate=True)
    except (binascii.Error, ValueError):
        return None
    usuario, separador, senha = par.partition(b":")
    if not separador:
        return None
    return usuario, senha


def _resumo(valor: bytes) -> bytes:
    return hashlib.sha256(valor).digest()


def credenciais_validas(cabecalho: str | None, senha: str) -> bool:
    """Usuário e senha comparados pelo SHA-256, sem parar no primeiro que falha.

    compare_digest leva tempo constante só entre valores do mesmo tamanho; com
    tamanhos diferentes, o tempo revelaria o comprimento da senha. O resumo
    tem sempre 32 bytes. Em bytes porque compare_digest com str recusa texto
    fora do ASCII, e uma senha com acento viraria 500 em vez de 401.
    """
    par = ler_basic(cabecalho)
    if par is None:
        return False
    usuario_ok = hmac.compare_digest(_resumo(par[0]), _resumo(USUARIO.encode("utf-8")))
    senha_ok = hmac.compare_digest(_resumo(par[1]), _resumo(senha.encode("utf-8")))
    return usuario_ok & senha_ok


def pagina_de_erro(codigo: int) -> tuple[Response, int]:
    """Página genérica: só a mensagem fixa do código, sem detalhe do erro."""
    codigo = codigo if codigo in MENSAGENS else 500
    resposta = Response(
        render_template("erro.html", codigo=codigo, mensagem=MENSAGENS[codigo]),
        mimetype="text/html",
    )
    if codigo == 401:
        resposta.headers["WWW-Authenticate"] = DESAFIO
    return resposta, codigo


def conta_no_limite_de_401(resposta: Response) -> bool:
    """Todo 401 conta, menos o da saída pedida por quem acertou a senha."""
    return resposta.status_code == 401 and not g.get("saida_autenticada", False)


def numero_da_pagina() -> int:
    """?pagina= de 1 a MAX_PAGINA; qualquer outra coisa é página que não existe."""
    valor = request.args.get("pagina", "1")
    if not PAGINA.fullmatch(valor) or not 1 <= int(valor) <= MAX_PAGINA:
        abort(404)
    return int(valor)


def numero_de_paginas(total: int, por_pagina: int) -> int:
    """Páginas para o total, arredondando para cima; lista vazia tem uma."""
    return max(1, -(-total // por_pagina))


def larguras_barra(validas: object, rejeitadas: object, falhas: object) -> dict:
    """Divide LARGURA_BARRA pelas três partes em inteiros que somam o total.

    Maiores restos: cada parte recebe o piso da sua fração e as sobras vão
    para os maiores restos. Parte presente nunca some: ganha ao menos 1, tirado
    da maior. Contagem fora de inteiro não negativo (banco adulterado) vale 0.
    """
    contagens = [db.inteiro_lido(c) for c in (validas, rejeitadas, falhas)]
    total = sum(contagens)
    if total == 0:
        return dict.fromkeys(PARTES_BARRA, 0)
    larguras = [c * LARGURA_BARRA // total for c in contagens]
    restos = sorted(
        range(3), key=lambda i: contagens[i] * LARGURA_BARRA % total, reverse=True
    )
    for i in restos[: LARGURA_BARRA - sum(larguras)]:
        larguras[i] += 1
    for i in range(3):
        if contagens[i] and not larguras[i]:
            larguras[larguras.index(max(larguras))] -= 1
            larguras[i] = 1
    return dict(zip(PARTES_BARRA, larguras))


def largura_do_grupo(total: object, maior: object) -> int:
    """Barra do grupo na escala do maior deles; grupo presente ganha ao menos 1."""
    total, maior = db.inteiro_lido(total), db.inteiro_lido(maior)
    if not total or not maior:
        return 0
    return max(1, min(total, maior) * LARGURA_BARRA // maior)


def percentual(parte: int, total: int) -> str:
    """Uma casa decimal com vírgula: 1 de 3 vira 33,3%; total zero vira 0,0%."""
    valor = parte * 100 / total if total else 0.0
    return f"{valor:.1f}%".replace(".", ",")


def variacao(agora: tuple[int, int], antes: tuple[int, int]) -> str:
    """Diferença entre duas proporções (parte, total), em pontos percentuais.

    Sem base num dos lados não há o que comparar, e o texto diz isso.
    """
    if not agora[1] or not antes[1]:
        return "sem período anterior para comparar"
    pontos = round(agora[0] * 100 / agora[1] - antes[0] * 100 / antes[1], 1)
    if not pontos:
        return "igual ao período anterior"
    sinal = "+" if pontos > 0 else "\u2212"
    return f"{sinal}{abs(pontos):.1f} p.p. em relação às anteriores".replace(
        ".", ",", 1
    )


def metricas(recentes: list[dict]) -> dict:
    """Últimas JANELA execuções comparadas com as JANELA de antes delas."""

    def somar(execucoes: list[dict]) -> tuple[tuple[int, int], tuple[int, int]]:
        falhas = sum(e["status"] == STATUS_FALHA for e in execucoes)
        problemas = sum(e["problemas"] for e in execucoes)
        entregas = sum(e["entregas"] for e in execucoes)
        return (problemas, entregas), (falhas, len(execucoes))

    atuais, anteriores = recentes[-JANELA:], recentes[:-JANELA]
    problemas, falhas = somar(atuais)
    problemas_antes, _ = somar(anteriores)
    return {
        "n": len(atuais),
        "problemas": percentual(*problemas),
        "n_entregas": problemas[1],
        "variacao_problemas": variacao(problemas, problemas_antes),
        "falhas": percentual(*falhas),
        "n_falhas": falhas[0],
    }


def datas_do_eixo(execucoes: list[dict]) -> list[dict]:
    """Datas da primeira, da do meio e da última execução, com a posição em %.

    Com poucas barras, as datas ficariam umas sobre as outras: a última só entra
    a partir de 8 execuções e a do meio, de 16. Horário fora do formato não sai.
    """
    ultima = len(execucoes) - 1
    posicoes = [(0, 0.0, "start")]
    if ultima >= 15:
        posicoes.append((ultima // 2, 0.5, "middle"))
    if ultima >= 7:
        posicoes.append((ultima, 1.0, "end"))
    datas = []
    for numero, desvio, ancora in posicoes:
        try:
            dia = datetime.strptime(
                str(execucoes[numero]["inicio"]), FORMATO_HORARIO_UTC
            )
        except ValueError:
            continue
        datas.append(
            {
                "x": f"{(numero + desvio) * 100 / JANELA:.2f}%",
                "ancora": ancora,
                "texto": f"{dia:%d/%m}",
            }
        )
    return datas


def grafico(execucoes: list[dict]) -> dict | None:
    """Barras do percentual de linhas com problema, em inteiros do viewBox.

    None quando nenhuma execução leu entregas: a página mostra o estado vazio.
    A escala sobe em degraus até caber a maior barra. Barra presente nunca some.
    A média é a do período, total de problemas sobre total de entregas, o mesmo
    número do resumo, e não a média das taxas.
    """
    execucoes = execucoes[-JANELA:]
    taxas = [
        e["problemas"] * 100 / e["entregas"] if e["entregas"] else None
        for e in execucoes
    ]
    lidas = [min(taxa, 100) for taxa in taxas if taxa is not None]
    if not lidas:
        return None
    teto = next(degrau for degrau in ESCALAS_GRAFICO if max(lidas) <= degrau)
    problemas = sum(e["problemas"] for e in execucoes)
    entregas = sum(e["entregas"] for e in execucoes)
    media = percentual(problemas, entregas)
    altura_media = round(min(problemas * 100 / entregas, teto) * ALTURA_GRAFICO / teto)
    barras = []
    for numero, (execucao, taxa) in enumerate(zip(execucoes, taxas)):
        rotulo = f"{rotulo_execucao(execucao)}, {data_curta(execucao['inicio'])}"
        altura = 0
        if taxa is None:
            texto = "nenhuma entrega lida"
        else:
            altura = round(min(taxa, 100) * ALTURA_GRAFICO / teto)
            altura = max(altura, 1) if taxa else 0
            texto = (
                f"{percentual(execucao['problemas'], execucao['entregas'])} "
                f"({milhar(execucao['problemas'])} de {milhar(execucao['entregas'])})"
            )
        falhou = execucao["status"] == STATUS_FALHA
        barras.append(
            {
                "x": numero * PASSO_GRAFICO,
                "y": ALTURA_GRAFICO - altura,
                "altura": altura,
                # Em inteiros, sem arredondar: igual à média não é acima dela.
                "acima": execucao["problemas"] * entregas
                > problemas * execucao["entregas"],
                "falhou": falhou,
                "texto": f"{rotulo}: {texto}" + (", falha técnica" if falhou else ""),
            }
        )
    return {
        "barras": barras,
        "teto": teto,
        "media": {"y": ALTURA_GRAFICO - altura_media, "texto": f"média {media}"},
        "datas": datas_do_eixo(execucoes),
        "resumo": (
            f"Linhas com problema por execução: de {min(lidas):.1f}% a "
            f"{max(lidas):.1f}%, {lidas[-1]:.1f}% na mais recente com entregas, "
            f"média {media}"
        ).replace(".", ","),
    }


def milhar(numero: int) -> str:
    """Separador de milhar em português: 1234567 vira 1.234.567."""
    return f"{numero:,}".replace(",", ".")


def _partes_resultado(contagens: dict) -> list[str]:
    validas, rejeitadas, falhas = (
        db.inteiro_lido(contagens.get(nome))
        for nome in ("validas", "rejeitadas", "falhas_tecnicas")
    )
    return [
        f"{milhar(validas)} {'válida' if validas == 1 else 'válidas'}",
        f"{milhar(rejeitadas)} {'rejeitada' if rejeitadas == 1 else 'rejeitadas'}",
        f"{milhar(falhas)} {'falha técnica' if falhas == 1 else 'falhas técnicas'}",
    ]


def texto_resultado(contagens: dict) -> str:
    """Texto ao lado da barra: válidas e rejeitadas, e as falhas quando há.

    Espaço inseparável dentro de cada parte: a linha só quebra depois do "·".
    """
    partes = _partes_resultado(contagens)
    if not db.inteiro_lido(contagens.get("falhas_tecnicas")):
        partes = partes[:2]
    return " \u00b7 ".join(parte.replace(" ", "\u00a0") for parte in partes)


def rotulo_execucao(execucao: dict) -> str:
    """Nome do CSV, que o banco já devolve pela exibição segura."""
    return execucao["arquivo"] or SEM_ARQUIVO


def resultado_curto(contagens: dict) -> tuple[str, str]:
    """Texto da lista compacta: válidas e rejeitadas, e as falhas à parte.

    As falhas ficam numa linha própria, que só existe quando há alguma.
    """
    validas, _, falhas = _partes_resultado(contagens)
    rejeitadas = milhar(db.inteiro_lido(contagens.get("rejeitadas")))
    if not db.inteiro_lido(contagens.get("falhas_tecnicas")):
        falhas = ""
    return f"{validas} \u00b7 {rejeitadas} rej.", falhas


def rotulo_barra(contagens: dict) -> str:
    """aria-label do SVG: as três partes, mesmo as que valem zero."""
    return "Proporção: " + ", ".join(_partes_resultado(contagens))


def larguras_da_execucao(contagens: dict) -> dict:
    return larguras_barra(
        contagens.get("validas"),
        contagens.get("rejeitadas"),
        contagens.get("falhas_tecnicas"),
    )


def grupo_filtravel(campo: object, motivo: object) -> bool:
    """Grupo vira link e filtro só se couber nos limites que a API aceita."""
    return (
        isinstance(campo, str)
        and isinstance(motivo, str)
        and 0 < len(campo) <= MAX_CAMPO
        and 0 < len(motivo) <= MAX_TEXTO
    )


def codigo_do_grupo(campo: str, motivo: str) -> str:
    """Código curto do par para a URL; identifica o grupo, não protege nada."""
    return hashlib.sha256(f"{campo}\0{motivo}".encode()).hexdigest()[:8]


def com_codigo(grupo: dict) -> dict:
    """Grupo com o código do link, ou None quando não pode virar filtro."""
    campo, motivo = grupo["campo"], grupo["motivo"]
    filtravel = grupo_filtravel(campo, motivo)
    return grupo | {"codigo": codigo_do_grupo(campo, motivo) if filtravel else None}


def grupo_do_filtro(grupos: list[dict]) -> dict | None:
    """?grupo= só vale se for o código de um grupo da própria execução."""
    codigo = request.args.get("grupo", "")
    if not CODIGO_GRUPO.fullmatch(codigo):
        return None
    return next((g for g in grupos if g["codigo"] == codigo), None)


def link_rejeicoes(run_id: str, codigo: str | None, pagina: int | None = None) -> str:
    """Link da tabela de rejeições, com o filtro atual e a página."""
    return url_for(
        "painel.detalhe",
        run_id=run_id,
        grupo=codigo,
        pagina=pagina,
        _anchor="tabela-rejeicoes",
    )


def status_do_filtro() -> str | None:
    """?status= só vale se for um dos status conhecidos; o resto mostra todas."""
    valor = request.args.get("status")
    return valor if valor in ROTULOS_STATUS else None


def visivel(texto: object) -> str:
    """Texto do banco para o HTML: invisíveis neutralizados e teto de caracteres.

    O escape de HTML fica com o autoescape do Jinja, depois deste filtro.
    """
    texto = texto_visivel(str(texto))
    if len(texto) > MAX_EXIBIDO:
        return texto[: MAX_EXIBIDO - 1] + "\u2026"
    return texto


MESES = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


def data_por_extenso(texto: object) -> str:
    """Horário da API por extenso: 2026-12-18T10:00:00Z vira 18 de dezembro de 2026, 10:00 UTC.

    Fora do formato gravado pela API, sai o texto neutralizado, sem erro.
    """
    try:
        momento = datetime.strptime(str(texto), FORMATO_HORARIO_UTC)
    except ValueError:
        return visivel(texto)
    return (
        f"{momento.day} de {MESES[momento.month - 1]} de {momento.year}, "
        f"{momento:%H:%M} UTC"
    )


def data_curta(texto: object) -> str:
    """Horário da API na lista: 2026-12-18T21:46:06Z vira 18/12 21:46 UTC.

    Fora do formato gravado pela API, sai o texto neutralizado, sem erro.
    """
    try:
        momento = datetime.strptime(str(texto), FORMATO_HORARIO_UTC)
    except ValueError:
        return visivel(texto)
    return f"{momento:%d/%m %H:%M} UTC"


def agora() -> datetime:
    return datetime.now(UTC)


def dados_do_pdf(conexao: sqlite3.Connection, run_id: str) -> DadosHistorico | None:
    """Lê a execução e as rejeições em páginas, até o teto do PDF."""
    execucao = db.buscar_execucao(conexao, run_id, db.MAX_LIMITE, 0)
    if execucao is None:
        return None
    rejeicoes = execucao["rejeicoes"]
    total = db.inteiro_lido(execucao["rejeicoes_registradas"])
    while len(rejeicoes) < min(total, MAX_REJEICOES_PDF):
        pagina = db.buscar_execucao(conexao, run_id, db.MAX_LIMITE, len(rejeicoes))
        if pagina is None or not pagina["rejeicoes"]:
            break
        rejeicoes += pagina["rejeicoes"]
    return DadosHistorico(
        run_id=run_id,
        arquivo=rotulo_execucao(execucao),
        status=ROTULOS_STATUS.get(execucao["status"], STATUS_DESCONHECIDO),
        inicio=data_por_extenso(execucao["inicio"]),
        fim=data_por_extenso(execucao["fim"]),
        contagens=execucao["contagens"],
        avisos=execucao["avisos"],
        rejeicoes=rejeicoes,
        total_rejeicoes=total,
    )


def criar_painel(config: ConfigAPI, limiter: Limiter) -> Blueprint:
    # Um PDF por vez: montar ocupa CPU, e o servidor tem poucas threads.
    gerando_pdf = threading.Lock()
    limite_pdf = limits.parse(config.limite_pdf)
    painel = Blueprint(
        "painel",
        __name__,
        url_prefix="/painel",
        template_folder="templates",
        static_folder="static",
    )

    def conexao() -> sqlite3.Connection:
        if "conexao" not in g:
            g.conexao = db.conectar_leitura(config.banco)
        return g.conexao

    @painel.teardown_request
    def _fechar_conexao(_erro):
        conexao_aberta = g.pop("conexao", None)
        if conexao_aberta is not None:
            conexao_aberta.close()

    @painel.app_template_filter("rotulo_status")
    def _rotulo_status(status: str) -> str:
        return ROTULOS_STATUS.get(status, STATUS_DESCONHECIDO)

    @painel.app_template_filter("classe_status")
    def _classe_status(status: str) -> str:
        return CLASSES_STATUS.get(status, "neutro")

    painel.add_app_template_filter(visivel, "visivel")
    painel.add_app_template_filter(rotulo_execucao, "rotulo_execucao")
    painel.add_app_template_filter(data_por_extenso, "extenso")
    painel.add_app_template_filter(data_curta, "curta")
    painel.add_app_template_filter(milhar, "milhar")
    painel.add_app_template_filter(texto_resultado, "texto_resultado")
    painel.add_app_template_filter(resultado_curto, "resultado_curto")
    painel.add_app_template_filter(rotulo_barra, "rotulo_barra")
    painel.add_app_template_filter(larguras_da_execucao, "larguras")

    @painel.before_request
    def _exigir_senha():
        cabecalho = request.headers.get("Authorization")
        if not credenciais_validas(cabecalho, config.senha_painel):
            logger.warning("painel: autenticação recusada de %r", request.remote_addr)
            return pagina_de_erro(401)
        return None

    @painel.get("/")
    def lista():
        pagina = numero_da_pagina()
        status = status_do_filtro()
        # Autorizador mais restrito: a lista não lê valor rejeitado.
        g.conexao = db.conectar_lista(config.banco)
        execucoes = db.listar_execucoes(
            conexao(), POR_PAGINA, (pagina - 1) * POR_PAGINA, status
        )
        if pagina > 1 and not execucoes:
            abort(404)
        resumo = db.resumir_execucoes(conexao())
        recentes = db.execucoes_recentes(conexao(), 2 * JANELA)
        por_status = db.contar_por_status(conexao())
        motivos = db.motivos_frequentes(conexao(), JANELA)
        for motivo in motivos:
            # O primeiro é o mais comum: dá a escala das barras.
            motivo["largura"] = largura_do_grupo(motivo["total"], motivos[0]["total"])
        total = resumo["total"] if status is None else por_status.get(status, 0)
        # Só os status conhecidos viram chip; gravado fora da lista conta em Todas.
        chips = [(None, "Todas", resumo["total"])] + [
            (chave, rotulo, por_status.get(chave, 0))
            for chave, rotulo in ROTULOS_STATUS.items()
        ]
        return render_template(
            "lista.html",
            largura_barra=LARGURA_BARRA,
            execucoes=execucoes,
            pagina=pagina,
            paginas=numero_de_paginas(total, POR_PAGINA),
            total=total,
            comando=COMANDO_EXECUTAR,
            comandos_demo=COMANDOS_DEMO,
            status=status,
            resumo=resumo,
            # astimezone() sem argumento usa o fuso do sistema.
            atualizado=agora().astimezone(),
            metricas=metricas(recentes),
            grafico=grafico(recentes),
            motivos=motivos,
            janela=JANELA,
            largura_grafico=JANELA * PASSO_GRAFICO,
            passo_grafico=PASSO_GRAFICO,
            altura_grafico=ALTURA_GRAFICO,
            chips=chips,
        )

    @painel.get("/sair")
    def sair():
        """Responde 401 com o mesmo desafio: o navegador descarta a credencial.

        Só chega aqui quem passou pela senha; sem ela, o before_request já
        devolveu o 401 comum, que conta no limite.
        """
        g.saida_autenticada = True
        resposta = Response(render_template("saiu.html"), mimetype="text/html")
        resposta.headers["WWW-Authenticate"] = DESAFIO
        return resposta, 401

    @painel.get("/execucoes/<run_id>")
    def detalhe(run_id: str):
        if not RUN_ID.fullmatch(run_id):
            abort(404)
        pagina = numero_da_pagina()
        agrupado = db.agrupar_rejeicoes(conexao(), run_id, db.MAX_GRUPOS)
        grupos = [com_codigo(g) for g in agrupado["grupos"]]
        maior = max((g["total"] for g in grupos), default=0)
        for grupo in grupos:
            grupo["largura"] = largura_do_grupo(grupo["total"], maior)
        atual = grupo_do_filtro(grupos)
        execucao = db.buscar_execucao(
            conexao(),
            run_id,
            REJEICOES_POR_PAGINA,
            (pagina - 1) * REJEICOES_POR_PAGINA,
            atual["campo"] if atual else None,
            atual["motivo"] if atual else None,
        )
        if execucao is None:
            abort(404)
        valores = [exibir_valor(r["campo"], r["valor"]) for r in execucao["rejeicoes"]]
        for rejeicao, valor in zip(execucao["rejeicoes"], valores):
            rejeicao["valor"] = valor
        total = db.inteiro_lido(execucao["rejeicoes_registradas"])
        return render_template(
            "detalhe.html",
            largura_barra=LARGURA_BARRA,
            link=link_rejeicoes,
            e=execucao,
            oculto=VALOR_OCULTO in (execucao["arquivo"], *valores),
            pagina=pagina,
            paginas=numero_de_paginas(total, REJEICOES_POR_PAGINA),
            # A CLI manda no máximo MAX_REJEICOES; total igual indica corte.
            limitada=agrupado["total_rejeicoes"] >= MAX_REJEICOES,
            max_rejeicoes=MAX_REJEICOES,
            grupo_atual=atual,
            grupos=grupos,
            total_rejeicoes=agrupado["total_rejeicoes"],
            outros=agrupado["total_grupos"] - len(grupos),
        )

    @painel.get("/execucoes/<run_id>/pdf")
    def pdf(run_id: str):
        """PDF montado na hora, na memória: nenhum arquivo fica no servidor.

        O limite é contado direto, e não com limiter.limit(): como decorador ou
        como contexto, ele muda os limites que a rota já tem, e as senhas
        erradas nela deixariam de contar no limite de 401.
        """
        if not RUN_ID.fullmatch(run_id):
            abort(404)
        dados = dados_do_pdf(conexao(), run_id)
        if dados is None:
            abort(404)
        if not gerando_pdf.acquire(blocking=False):
            abort(503)
        try:
            if not limiter.limiter.hit(limite_pdf, "pdf", get_remote_address()):
                abort(429)
            conteudo = pdf_do_historico(dados)
        finally:
            gerando_pdf.release()
        resposta = Response(conteudo, mimetype="application/pdf")
        resposta.headers["Content-Disposition"] = (
            f'attachment; filename="relatorio-{run_id}.pdf"'
        )
        return resposta

    return painel

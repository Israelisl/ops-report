import contextlib
import io
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import islice
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    Image,
    LongTable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from ops_report.arquivos import (
    ArquivoRecusado,
    abrir_pasta,
    gravacao_atomica,
    ler_arquivo_comum,
)
from ops_report.images import ResultadoImagens
from ops_report.models import RUN_ID, Rejeicao, exibir_valor, texto_visivel
from ops_report.validation import ResultadoValidacao

logger = logging.getLogger(__name__)

# Limites para o PDF continuar legível e pequeno mesmo com o CSV no máximo.
MAX_REJEICOES_PDF = 500
MAX_MINIATURAS = 40
MAX_LINHAS_LOG = 100
# A miniatura gravada tem 200 px de lado e poucos KB; o teto é folgado.
MAX_BYTES_MINIATURA = 1024 * 1024
# O resumo do log já vem limitado a 21 tipos; o teto aqui não depende disso.
MAX_TIPOS_PDF = 21
MARGEM = 2 * cm
LADO_MINIATURA = 3.5 * cm
MINIATURAS_POR_LINHA = 4

ESTILOS = getSampleStyleSheet()
ESTILO_TABELA = TableStyle(
    [
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]
)


@dataclass(frozen=True)
class Totais:
    entregas: int
    validas: int
    rejeitadas: int
    falhas: int
    peso_total: Decimal
    frete_total: Decimal


@dataclass(frozen=True)
class DadosRelatorio:
    run_id: str
    data: date
    totais: Totais
    rejeicoes: list[Rejeicao]
    rejeicoes_omitidas: int
    resumo_log: dict
    miniaturas: list[tuple[str, Path]]
    miniaturas_omitidas: int
    fotos_recusadas: int


def preparar_dados(
    run_id: str,
    data: date,
    validacao: ResultadoValidacao,
    resumo_log: dict,
    imagens: ResultadoImagens,
    saida_imagens: Path,
) -> DadosRelatorio:
    """Junta o que o relatório mostra, sem nada de ReportLab.

    saida_imagens é a pasta onde processar_imagens gravou as miniaturas.
    """
    totais = Totais(
        entregas=len(validacao.validas)
        + validacao.linhas_rejeitadas
        + len(validacao.falhas),
        validas=len(validacao.validas),
        rejeitadas=validacao.linhas_rejeitadas,
        falhas=len(validacao.falhas),
        peso_total=sum((e.peso_kg for e in validacao.validas), Decimal("0")),
        frete_total=sum((e.valor_frete for e in validacao.validas), Decimal("0")),
    )
    miniaturas = _miniaturas_da_saida(imagens, saida_imagens)
    return DadosRelatorio(
        run_id=run_id,
        data=data,
        totais=totais,
        rejeicoes=validacao.rejeicoes[:MAX_REJEICOES_PDF],
        rejeicoes_omitidas=max(0, len(validacao.rejeicoes) - MAX_REJEICOES_PDF),
        resumo_log=resumo_log,
        miniaturas=miniaturas[:MAX_MINIATURAS],
        miniaturas_omitidas=max(0, len(miniaturas) - MAX_MINIATURAS),
        fotos_recusadas=len(imagens.rejeicoes),
    )


def _miniaturas_da_saida(
    imagens: ResultadoImagens, saida_imagens: Path
) -> list[tuple[str, Path]]:
    """Só aceita miniatura cujo caminho real fica na pasta de saída das imagens.

    O resolve() segue links simbólicos, então um link dentro da saída que
    aponte para fora também é descartado. O PDF lê o caminho já resolvido.
    """
    base = saida_imagens.resolve()
    aceitas = []
    ignoradas = 0
    for processada in imagens.processadas:
        caminho = processada.miniatura.resolve()
        if not caminho.is_relative_to(base):
            if ignoradas < MAX_LINHAS_LOG:
                logger.warning(
                    "miniatura %r ignorada: fora da pasta de saída", processada.nome
                )
            ignoradas += 1
            continue
        aceitas.append((processada.nome, caminho))
    if (excedente := ignoradas - MAX_LINHAS_LOG) > 0:
        logger.warning(
            "%d miniatura(s) ignorada(s) sem linha própria no log: teto de %d",
            excedente,
            MAX_LINHAS_LOG,
        )
    return aceitas


def nome_arquivo(run_id: str, data: date) -> str:
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("run_id inválido para nome de arquivo")
    return f"relatorio-{data:%Y-%m-%d}-{run_id}.pdf"


def _p(texto: object, estilo: str = "BodyText") -> Paragraph:
    """Único jeito de pôr texto num Paragraph neste módulo: sempre escapado.

    O Paragraph interpreta marcação parecida com HTML (<b>, <font>, <img src>,
    <a href>). Sem o escape, um valor do CSV ou do log viraria marcação, e um
    <img src="file:..."> faria o ReportLab abrir o arquivo. Antes do escape,
    caractere não imprimível vira \\uXXXX, mesmo que já devesse vir assim.
    """
    return Paragraph(escape(texto_visivel(str(texto))), ESTILOS[estilo])


def _numero(valor: Decimal) -> str:
    return f"{valor:,.2f}".translate(str.maketrans(",.", ".,"))


def _tabela(linhas: list[list], larguras: list[float] | None = None) -> Table:
    tabela = LongTable(linhas, colWidths=larguras, repeatRows=1)
    tabela.setStyle(ESTILO_TABELA)
    return tabela


def _secao_totais(totais: Totais) -> list:
    linhas = [
        ["Indicador", "Valor"],
        ["Entregas no arquivo", str(totais.entregas)],
        ["Válidas", str(totais.validas)],
        ["Rejeitadas", str(totais.rejeitadas)],
        ["Falhas técnicas", str(totais.falhas)],
        ["Peso total (válidas)", f"{_numero(totais.peso_total)} kg"],
        ["Frete total (válidas)", f"R$ {_numero(totais.frete_total)}"],
    ]
    return [_p("Totais", "Heading2"), _tabela(linhas, [8 * cm, 6 * cm])]


def _secao_rejeicoes(dados: DadosRelatorio) -> list:
    story: list = [_p("Rejeições", "Heading2")]
    if not dados.rejeicoes:
        return story + [_p("Nenhuma rejeição.")]
    linhas = [[_p("Linha"), _p("Campo"), _p("Valor"), _p("Motivo")]]
    linhas += [
        [_p(r.linha), _p(r.campo), _p(exibir_valor(r.campo, r.valor)), _p(r.motivo)]
        for r in dados.rejeicoes
    ]
    story.append(_tabela(linhas, [1.6 * cm, 3.6 * cm, 6.6 * cm, 5.2 * cm]))
    if dados.rejeicoes_omitidas:
        story.append(_p(f"Mais {dados.rejeicoes_omitidas} rejeições fora do PDF."))
    return story


def _secao_log(resumo: dict) -> list:
    story: list = [_p("Resumo do log", "Heading2")]
    if resumo["falha"]:
        return story + [_p(f"Log não analisado: {resumo['falha']}")]
    story.append(_p(f"Linhas lidas: {resumo['linhas']}"))
    niveis = [["Nível", "Linhas"]]
    niveis += [[_p(n), str(q)] for n, q in resumo["por_nivel"].items()]
    story.append(_tabela(niveis, [8 * cm, 6 * cm]))
    if resumo["erros_por_tipo"]:
        por_tipo = resumo["erros_por_tipo"]
        tipos = [["Tipo de erro", "Ocorrências"]]
        tipos += [[_p(t), str(q)] for t, q in islice(por_tipo.items(), MAX_TIPOS_PDF)]
        story += [Spacer(0, 0.3 * cm), _tabela(tipos, [8 * cm, 6 * cm])]
        if len(por_tipo) > MAX_TIPOS_PDF:
            story.append(_p(f"Mais {len(por_tipo) - MAX_TIPOS_PDF} tipos fora do PDF."))
    if resumo["erros_por_hora"]:
        horas = [["Hora", "Erros"]]
        horas += [[_p(f"{h}h"), str(q)] for h, q in resumo["erros_por_hora"].items()]
        story += [Spacer(0, 0.3 * cm), _tabela(horas, [8 * cm, 6 * cm])]
    if resumo["fora_do_padrao"]:
        story.append(_p(f"Linhas fora do padrão: {resumo['fora_do_padrao']}"))
        story += [
            _p(f"linha {a['linha']}: {a['texto']}", "Code")
            for a in resumo["amostras_fora_do_padrao"]
        ]
    return story


def _miniatura(nome: str, caminho: Path) -> list | None:
    try:
        conteudo = ler_arquivo_comum(caminho, MAX_BYTES_MINIATURA)
        largura, altura = ImageReader(io.BytesIO(conteudo)).getSize()
    except Exception as erro:  # noqa: BLE001 - foto ilegível não derruba o PDF
        logger.warning("miniatura %r ignorada: %s", nome, type(erro).__name__)
        return None
    escala = LADO_MINIATURA / max(largura, altura)
    imagem = Image(io.BytesIO(conteudo), largura * escala, altura * escala)
    return [imagem, _p(nome)]


def _secao_miniaturas(dados: DadosRelatorio) -> list:
    story: list = [_p("Comprovantes", "Heading2")]
    celulas = [
        celula
        for nome, caminho in dados.miniaturas[:MAX_MINIATURAS]
        if (celula := _miniatura(nome, caminho)) is not None
    ]
    if celulas:
        linhas = [
            celulas[i : i + MINIATURAS_POR_LINHA]
            for i in range(0, len(celulas), MINIATURAS_POR_LINHA)
        ]
        linhas[-1] += [""] * (MINIATURAS_POR_LINHA - len(linhas[-1]))
        largura = (A4[0] - 2 * MARGEM) / MINIATURAS_POR_LINHA
        story.append(Table(linhas, colWidths=[largura] * MINIATURAS_POR_LINHA))
    else:
        story.append(_p("Nenhuma miniatura disponível."))
    if dados.miniaturas_omitidas:
        story.append(_p(f"Mais {dados.miniaturas_omitidas} fotos fora do PDF."))
    if dados.fotos_recusadas:
        story.append(_p(f"Fotos recusadas no processamento: {dados.fotos_recusadas}"))
    return story


def montar_story(dados: DadosRelatorio) -> list:
    """Lista de flowables, na ordem em que aparecem no documento."""
    return [
        _p("Relatório de entregas", "Title"),
        _p(f"Execução {dados.run_id} · {dados.data:%d/%m/%Y}"),
        *_secao_totais(dados.totais),
        *_secao_rejeicoes(dados),
        *_secao_log(dados.resumo_log),
        *_secao_miniaturas(dados),
    ]


def destino_pdf(pasta: Path, nome: str) -> Path:
    """Devolve o caminho final do PDF, dentro da pasta.

    O resolve() segue links simbólicos: um link com o nome do PDF que aponte
    para fora da pasta é recusado. O temporário é sorteado e criado com
    O_EXCL por gravacao_atomica, que recusa qualquer coisa já no lugar.
    """
    base = pasta.resolve()
    caminho = base / nome
    if not caminho.resolve().is_relative_to(base):
        raise ValueError("destino do PDF fora da pasta de relatórios")
    return caminho


def gerar_pdf(dados: DadosRelatorio, pasta: Path) -> Path:
    """Grava o relatório em pasta e devolve o caminho do PDF.

    O PDF é montado num temporário em 0600 e só então renomeado, para nunca
    deixar um relatório pela metade com o nome final. O temporário é criado
    com O_CREAT | O_EXCL: se algo já existe com esse nome, mesmo um link
    criado depois da conferência ou um hardlink, nada é sobrescrito.
    """
    caminho = destino_pdf(pasta, nome_arquivo(dados.run_id, dados.data))

    def rodape(canvas, documento):
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(
            A4[0] - MARGEM, MARGEM / 2, f"{dados.run_id} · página {documento.page}"
        )

    with contextlib.ExitStack() as pilha:
        try:
            descritor = pilha.enter_context(abrir_pasta(caminho.parent))
        except ArquivoRecusado:
            raise ValueError("pasta de relatórios com link no caminho") from None
        except OSError as erro:
            raise ValueError(
                f"pasta de relatórios não pôde ser aberta: {type(erro).__name__}"
            ) from None
        _gravar_pdf(descritor, caminho.name, dados, rodape)
    return caminho


def _gravar_pdf(pasta: int, nome: str, dados: DadosRelatorio, rodape) -> None:
    try:
        with gravacao_atomica(pasta, nome) as arquivo:
            documento = SimpleDocTemplate(
                arquivo,
                pagesize=A4,
                leftMargin=MARGEM,
                rightMargin=MARGEM,
                topMargin=MARGEM,
                bottomMargin=MARGEM,
                title=f"Relatório {dados.run_id}",
                author="ops-report",
            )
            documento.build(
                montar_story(dados), onFirstPage=rodape, onLaterPages=rodape
            )
    except FileExistsError:
        raise ValueError("arquivo temporário do PDF já existe") from None

import argparse
import contextlib
import dataclasses
import io
import json
import logging
import logging.handlers
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from ops_report import api_client, health
from ops_report.arquivos import (
    MODO_DATA,
    ArquivoRecusado,
    abrir_para_anexar,
    abrir_pasta,
    gravacao_atomica,
    travar,
)
from ops_report.config import (
    CAMINHO_ENV,
    ConfigClienteAPI,
    ConfigInvalida,
    ConfigSMTP,
    LimitesHealth,
    carregar_cliente_api,
    carregar_health,
    carregar_smtp,
)
from ops_report.generator import PROPORCAO_ERROS, SEED, gerar
from ops_report.images import ResultadoImagens, processar_imagens
from ops_report.logs import analisar_log
from ops_report.mailer import enviar_relatorio
from ops_report.models import (
    FORMATO_HORARIO_UTC,
    RUN_ID,
    STATUS_FALHA,
    STATUS_REJEICOES,
    Contagens,
    Rejeicao,
    ResumoExecucao,
    novo_run_id,
    status_da_execucao,
)
from ops_report.report_pdf import gerar_pdf, preparar_dados
from ops_report.validation import ArquivoInvalido, validar_csv

logger = logging.getLogger(__name__)

# Relativo à pasta atual, como no gerador: o run_daily.sh entra na raiz do
# projeto antes de chamar a CLI.
DADOS = Path("data")
ARQUIVO_CSV = "entregas.csv"
ARQUIVO_LOG = "ops-report.log"
ARQUIVO_TRAVA = ".executar.trava"
MAX_BYTES_ARQUIVO_LOG = 1024 * 1024
ARQUIVOS_LOG_ANTIGOS = 5
NIVEIS_LOG = ("DEBUG", "INFO", "WARNING", "ERROR")
FORMATO_LOG = "%(asctime)s %(levelname)s run_id=%(run_id)s %(name)s %(message)s"

# Avisos: texto fixo, nunca com dado externo. Não derrubam a execução nem
# mudam o código de saída; entram no status e no resumo.
AVISO_HEALTH = "health check: falha técnica ao medir a máquina"
AVISO_ALERTA_SAUDE = "health check: e-mail de alerta não enviado"
AVISO_LOG = "análise do log: falha técnica"
AVISO_IMAGENS = "imagens: pasta de saída recusada"
AVISO_PDF = "relatório PDF não gerado"
AVISO_EMAIL = "e-mail não enviado"
AVISO_API = "API: relatório não registrado"


class _ArquivoDeLog(logging.handlers.RotatingFileHandler):
    """Abre o log (e o novo, depois de cada rotação) em 0600, sem seguir link.

    A rotação só renomeia: os arquivos antigos mantêm o 0600.
    """

    def _open(self):
        return abrir_para_anexar(Path(self.baseFilename))


@contextlib.contextmanager
def registrar_execucao(run_id: str, nivel: str, dados: Path) -> Iterator[None]:
    """Liga o log da execução em dados/logs e no console até o fim do bloco.

    O run_id entra em todo registro pela fábrica de registros do logging:
    um filtro preso a um logger não alcança os registros dos loggers filhos
    (ops_report.validation, ops_report.images...), e a fábrica alcança
    qualquer um, inclusive os que o assertLogs captura. Horários em UTC.
    data/ é criada em 0700; link em data/ ou em logs/ é recusado.
    """
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("run_id fora do padrão")
    with (
        abrir_pasta(dados, criar=True, modo=MODO_DATA, privada=True) as pasta_dados,
        abrir_pasta(Path("logs"), criar=True, dentro=pasta_dados, propria=True),
    ):
        pass
    formatador = logging.Formatter(FORMATO_LOG, FORMATO_HORARIO_UTC)
    formatador.converter = time.gmtime
    arquivo = _ArquivoDeLog(
        dados / "logs" / ARQUIVO_LOG,
        maxBytes=MAX_BYTES_ARQUIVO_LOG,
        backupCount=ARQUIVOS_LOG_ANTIGOS,
        encoding="utf-8",
    )
    console = logging.StreamHandler(sys.stderr)
    for handler in (arquivo, console):
        handler.setFormatter(formatador)

    fabrica_anterior = logging.getLogRecordFactory()

    def fabrica(*args, **kwargs):
        registro = fabrica_anterior(*args, **kwargs)
        registro.run_id = run_id
        return registro

    pacote = logging.getLogger("ops_report")
    anterior = (pacote.level, pacote.propagate, list(pacote.handlers))
    logging.setLogRecordFactory(fabrica)
    pacote.handlers = [arquivo, console]
    pacote.setLevel(nivel)
    pacote.propagate = False
    try:
        yield
    finally:
        pacote.propagate, pacote.handlers = anterior[1:]
        pacote.setLevel(anterior[0])
        logging.setLogRecordFactory(fabrica_anterior)
        arquivo.close()


def gravar_resumo(resumo: ResumoExecucao, pasta: Path) -> Path:
    """Grava o resumo em JSON na pasta, de forma atômica e em 0600.

    O json.dump escreve em partes no temporário: um erro no meio apaga o
    temporário e nenhum resumo pela metade fica com o nome final.
    """
    nome = f"resumo-{resumo.run_id}.json"
    with abrir_pasta(pasta) as descritor, gravacao_atomica(descritor, nome) as binario:
        texto = io.TextIOWrapper(binario, encoding="utf-8")
        json.dump(resumo.para_dict(), texto, ensure_ascii=False, indent=2)
        texto.flush()
        texto.detach()
    return pasta / nome


@dataclasses.dataclass
class _Execucao:
    run_id: str
    inicio: datetime
    pasta: Path
    contagens: Contagens = dataclasses.field(default_factory=Contagens)
    avisos: list[str] = dataclasses.field(default_factory=list)
    health: dict | None = None
    rejeicoes: list[Rejeicao] = dataclasses.field(default_factory=list)
    api: ConfigClienteAPI | None = None

    def avisar(self, aviso: str) -> None:
        logger.warning("%s", aviso)
        self.avisos.append(aviso)

    def _resumo(self, falhou: bool, fim: datetime) -> ResumoExecucao:
        return ResumoExecucao(
            run_id=self.run_id,
            inicio=self.inicio,
            fim=fim,
            contagens=self.contagens,
            status=status_da_execucao(falhou, self.contagens.ocorrencias, self.avisos),
            avisos=tuple(self.avisos),
            health=self.health,
        )

    def concluir(self, falhou: bool = False) -> str:
        """Registra na API, grava o resumo e devolve o status.

        A API recebe o resumo de antes do envio; se ela não registrar, o aviso
        entra só no resumo gravado aqui, que guarda o lote mesmo sem a API.
        Resumo não gravado é falha.
        """
        fim = datetime.now(UTC)
        resumo = self._resumo(falhou, fim)
        if self.api is not None:
            relatorio = api_client.montar_relatorio(resumo, self.rejeicoes, ARQUIVO_CSV)
            if not api_client.enviar_relatorio(self.api, relatorio):
                self.avisar(AVISO_API)
                resumo = self._resumo(falhou, fim)
        status = resumo.status
        try:
            gravar_resumo(resumo, self.pasta)
        except (OSError, ArquivoRecusado, ValueError) as erro:
            logger.error("resumo não gravado: %s", type(erro).__name__)
            return STATUS_FALHA
        return status


def _medir_saude(
    execucao: _Execucao, limites: LimitesHealth, config: ConfigSMTP, dados: Path
) -> None:
    try:
        saude = health.verificar(limites, config, dados / "health_estado.json")
    except Exception as erro:  # noqa: BLE001 - falha técnica vira aviso
        logger.warning("health check: %s", type(erro).__name__)
        saude = None
    if saude is not None:
        execucao.health = dataclasses.asdict(saude)
    if saude is None or saude.falha:
        execucao.avisar(AVISO_HEALTH)
    elif saude.alerta_nao_enviado:
        execucao.avisar(AVISO_ALERTA_SAUDE)


def _fluxo(execucao: _Execucao, env: Path, dados: Path) -> str:
    """Health check, validação, log, imagens, PDF e e-mail; devolve o status.

    Configuração inválida e CSV que não pode ser lido encerram com falha.
    Qualquer outra falha técnica vira aviso e a execução segue.
    """
    entrada = dados / "input"
    try:
        config = carregar_smtp(env)
        limites = carregar_health(env)
        api = carregar_cliente_api(env)
    except ConfigInvalida as erro:
        print(f"configuração inválida: {erro}", file=sys.stderr)
        logger.error("configuração inválida")
        return execucao.concluir(falhou=True)
    execucao.api = api
    _medir_saude(execucao, limites, config, dados)
    try:
        validacao = validar_csv(entrada / ARQUIVO_CSV)
    except ArquivoInvalido as erro:
        print(f"CSV não processado: {erro}", file=sys.stderr)
        logger.error("CSV de entrada não processado")
        return execucao.concluir(falhou=True)
    execucao.rejeicoes = validacao.rejeicoes
    resumo_log = analisar_log(entrada / "operacoes.log")
    if resumo_log["falha"]:
        execucao.avisar(AVISO_LOG)
    saida_imagens = execucao.pasta / "imagens"
    nomes = [e.foto_comprovante for e in validacao.validas if e.foto_comprovante]
    try:
        imagens = processar_imagens(entrada / "imagens", nomes, saida_imagens)
    except ValueError:
        execucao.avisar(AVISO_IMAGENS)
        imagens = ResultadoImagens()
    dados_pdf = preparar_dados(
        execucao.run_id,
        execucao.inicio.date(),
        validacao,
        resumo_log,
        imagens,
        saida_imagens,
    )
    totais = dados_pdf.totais
    execucao.contagens = Contagens(
        entregas=totais.entregas,
        validas=totais.validas,
        rejeitadas=totais.rejeitadas,
        falhas_tecnicas=totais.falhas,
        fotos_processadas=len(imagens.processadas),
        fotos_rejeitadas=len(imagens.rejeicoes),
    )
    try:
        pdf = gerar_pdf(dados_pdf, execucao.pasta)
    except Exception as erro:  # noqa: BLE001 - PDF que falha não derruba o lote
        logger.error("PDF: %s", type(erro).__name__)
        execucao.avisar(AVISO_PDF)
        execucao.avisar(AVISO_EMAIL)
        return execucao.concluir()
    assunto = f"ops-report: relatório {execucao.run_id}"
    corpo = (
        f"Relatório da execução {execucao.run_id} em anexo.\n"
        f"Entregas válidas: {totais.validas}; rejeitadas: {totais.rejeitadas}; "
        f"falhas técnicas: {totais.falhas}.\n"
    )
    if not enviar_relatorio(config, pdf, assunto, corpo):
        execucao.avisar(AVISO_EMAIL)
    return execucao.concluir()


def _abrir_saida(dados: Path, run_id: str) -> Path:
    """Cria data/output/<run_id>/ sem seguir link em nenhuma parte."""
    with (
        abrir_pasta(dados, criar=True, modo=MODO_DATA, privada=True) as pasta_dados,
        abrir_pasta(
            Path("output"), criar=True, dentro=pasta_dados, propria=True
        ) as pasta_saida,
        abrir_pasta(Path(run_id), criar=True, dentro=pasta_saida, propria=True),
    ):
        pass
    return dados / "output" / run_id


def executar(args: argparse.Namespace) -> int:
    """Roda o fluxo diário: 0 sem rejeições, 1 falha técnica, 2 com rejeições.

    O run_id nasce aqui, nunca vem de fora. Avisos não mudam o código. A
    trava exclusiva vale a execução inteira: duas instâncias rotacionando o
    mesmo log perderiam linhas (uma escreve no arquivo que a outra apagou), e
    a segunda sai com 1 antes de tocar em qualquer coisa.
    """
    run_id = novo_run_id()
    inicio = datetime.now(UTC)
    with contextlib.ExitStack() as pilha:
        try:
            dados = pilha.enter_context(
                abrir_pasta(DADOS, criar=True, modo=MODO_DATA, privada=True)
            )
            pilha.enter_context(travar(dados, ARQUIVO_TRAVA))
        except BlockingIOError:
            print("outra execução em andamento; nada foi feito", file=sys.stderr)
            return 1
        except ArquivoRecusado as erro:
            # Detalhe constante: dono, permissão (com o chmod a usar) ou link.
            print(f"pasta de dados recusada: {erro}", file=sys.stderr)
            return 1
        except OSError as erro:
            print(f"trava não obtida: {type(erro).__name__}", file=sys.stderr)
            return 1
        try:
            pilha.enter_context(registrar_execucao(run_id, args.nivel_log, DADOS))
        except (OSError, ArquivoRecusado) as erro:
            print(f"log não iniciado: {type(erro).__name__}", file=sys.stderr)
            return 1
        logger.info("execução iniciada")
        try:
            pasta = _abrir_saida(DADOS, run_id)
        except (OSError, ArquivoRecusado) as erro:
            logger.error("pasta de saída recusada: %s", type(erro).__name__)
            status, avisos = STATUS_FALHA, 0
        else:
            execucao = _Execucao(run_id, inicio, pasta)
            status = _fluxo(execucao, args.env, DADOS)
            avisos = len(execucao.avisos)
        logger.info("execução terminada: status %s, %d aviso(s)", status, avisos)
    if status == STATUS_FALHA:
        return 1
    if status == STATUS_REJEICOES:
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ops_report", description="Relatório diário de entregas"
    )
    comandos = parser.add_subparsers(dest="comando", required=True)
    execucao = comandos.add_parser(
        "executar",
        help="valida, gera o PDF, envia por e-mail e grava o resumo",
        description=(
            "Saída: 0 sem rejeições, 1 falha técnica, 2 concluído com rejeições. "
            "A saída fica em data/output/<run_id>/ e o log em data/logs/."
        ),
    )
    execucao.add_argument("--env", type=Path, default=CAMINHO_ENV, help="arquivo .env")
    execucao.add_argument(
        "--nivel-log", choices=NIVEIS_LOG, default="INFO", help="nível do log"
    )
    geracao = comandos.add_parser(
        "gerar",
        help="gera os dados sintéticos em data/input",
        epilog=(
            "Atenção: data/input é substituída por inteiro a cada execução; "
            "arquivos de fora do gerador são apagados."
        ),
    )
    geracao.add_argument("--seed", type=int, default=SEED)
    geracao.add_argument("--proporcao-erros", type=float, default=PROPORCAO_ERROS)
    geracao.add_argument(
        "--hostil",
        action="store_true",
        help="acrescenta linhas com ataques simulados, para testar as defesas",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as saida:
        return 0 if saida.code == 0 else 1
    if args.comando == "gerar":
        return _gerar(args)
    return executar(args)


def _gerar(args: argparse.Namespace) -> int:
    destino = DADOS / "input"
    try:
        gerar(destino, args.seed, args.proporcao_erros, args.hostil)
    except ValueError as erro:
        print(f"dados não gerados: {erro}", file=sys.stderr)
        return 1
    except OSError as erro:
        print(f"dados não gerados: {type(erro).__name__}", file=sys.stderr)
        return 1
    print(f"Dados gerados em {destino}")
    return 0

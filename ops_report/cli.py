import contextlib
import io
import json
import logging
import logging.handlers
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from ops_report.arquivos import (
    MODO_DATA,
    abrir_para_anexar,
    abrir_pasta,
    gravacao_atomica,
)
from ops_report.models import FORMATO_HORARIO_UTC, RUN_ID, ResumoExecucao

logger = logging.getLogger(__name__)

# Relativo à pasta atual, como no gerador: o run_daily.sh entra na raiz do
# projeto antes de chamar a CLI.
DADOS = Path("data")
ARQUIVO_LOG = "ops-report.log"
MAX_BYTES_ARQUIVO_LOG = 1024 * 1024
ARQUIVOS_LOG_ANTIGOS = 5
NIVEIS_LOG = ("DEBUG", "INFO", "WARNING", "ERROR")
FORMATO_LOG = "%(asctime)s %(levelname)s run_id=%(run_id)s %(name)s %(message)s"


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
        abrir_pasta(dados, criar=True, modo=MODO_DATA) as pasta_dados,
        abrir_pasta(Path("logs"), criar=True, dentro=pasta_dados),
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

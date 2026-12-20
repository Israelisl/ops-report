import ast
import re
import subprocess  # nosec B404
import tempfile
import unicodedata
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PACOTE = RAIZ / "ops_report"
UNICO_COM_ARQUIVO = "arquivos.py"
UNICO_COM_RANDOM = "generator.py"

# (arquivo, chamada) -> justificativa. Fica vazio sempre que der.
EXCECOES_ARQUIVO = {
    ("images.py", "Image.open"): (
        "recebe um io.BytesIO com os bytes lidos por "
        "arquivos.ler_arquivo_comum, nunca um caminho"
    ),
}

CHAMADAS_DE_ARQUIVO = {
    "open",
    "io.open",
    "codecs.open",
    "os.open",
    "os.fdopen",
    "os.stat",
    "os.lstat",
    "os.replace",
    "os.rename",
    "os.chmod",
}
METODOS_DE_ARQUIVO = {
    "open",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "touch",
}
MODULOS_DE_ARQUIVO = {"tempfile", "shutil"}
PROIBIDAS = {"os.system", "eval", "exec", "yaml.load"}
IDENTIDADE_DA_MAQUINA = {
    "gethostname",
    "getfqdn",
    "gethostbyaddr",
    "platform.node",
    "platform.uname",
    "os.uname",
    "uname",
}
SMTP = {"SMTP", "SMTP_SSL", "LMTP"}
SUBPROCESSO = {"run", "call", "check_call", "check_output"}
HTTP = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
CATEGORIAS_PROIBIDAS = {"Cc", "Cf", "Zl", "Zp", "Co", "Cn"}
CONTROLES_PERMITIDOS = {"\n", "\r", "\t"}
NIVEIS_DE_LOG = {"debug", "info", "warning", "error", "critical", "exception", "log"}
TETOS_DE_LOG = {"MAX_LINHAS_LOG"}
# Formas aceitas de citar a exceção no log: o tipo, o motivo constante
# (ArquivoRecusado, MensagemInvalida, ImagemInvalida) e o tipo com o código SMTP.
DESCRITORES_DE_ERRO = {"_descrever"}
# Classe -> posição do motivo no construtor.
MOTIVOS = {"Rejeicao": 3, "RejeicaoImagem": 1, "FalhaTecnica": 1, "ImagemInvalida": 0}
NOME_DE_SEGREDO = re.compile(
    r"senha|password|passwd|token|segredo|secret|chave|api_?key|credencia", re.I
)
# O núcleo roda completo sem Flask: só web/ e mcp_server.py importam estes.
FORA_DO_NUCLEO = {"web", "mcp_server", "flask", "flask_limiter", "werkzeug", "jinja2"}
HOST_PERMITIDO = "127.0.0.1"
SERVIDORES_WSGI = {"serve", "create_server"}
# Sem "chave": no código ela é quase sempre chave de dicionário.
SEGREDO_COMPARADO = re.compile(
    r"token|senha|password|passwd|segredo|secret|api_?key|credencia|authorization|bearer",
    re.I,
)
COMPREENSOES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
DEFINICOES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _nome(no: ast.AST) -> str:
    if isinstance(no, ast.Name):
        return no.id
    if isinstance(no, ast.Attribute):
        return f"{_nome(no.value)}.{no.attr}"
    return "?"


def _palavra_chave(chamada: ast.Call, nome: str) -> ast.keyword | None:
    return next((k for k in chamada.keywords if k.arg == nome), None)


def _eh_log(no: ast.AST) -> bool:
    return (
        isinstance(no, ast.Call)
        and isinstance(no.func, ast.Attribute)
        and no.func.attr in NIVEIS_DE_LOG
        and _nome(no.func.value) in ("logger", "logging")
    )


def _constante(no: ast.AST) -> bool:
    """Literal, NOME_EM_MAIUSCULAS ou conta só com eles."""
    if isinstance(no, ast.Constant):
        return True
    if isinstance(no, ast.Name):
        return no.id.isupper()
    if isinstance(no, ast.BinOp):
        return _constante(no.left) and _constante(no.right)
    if isinstance(no, ast.UnaryOp):
        return _constante(no.operand)
    return False


def _iteravel_com_teto(no: ast.AST) -> bool:
    """range(...) de constantes ou fatia [:CONSTANTE]."""
    if isinstance(no, ast.Call) and _nome(no.func) == "range":
        return all(_constante(a) for a in no.args)
    if isinstance(no, ast.Subscript) and isinstance(no.slice, ast.Slice):
        fatia = no.slice
        return (
            fatia.upper is not None
            and _constante(fatia.upper)
            and (fatia.lower is None or _constante(fatia.lower))
            and fatia.step is None
        )
    return False


def _cita_teto(no: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id in TETOS_DE_LOG for n in ast.walk(no))


def _logs_em_contexto(raiz: ast.AST):
    """Gera (chamada, em_laco_sem_teto) para cada chamada, sem entrar em def."""

    def visitar(no: ast.AST, em_laco: bool):
        if isinstance(no, ast.Call):
            yield no, em_laco
        if isinstance(no, (ast.For, ast.AsyncFor)):
            yield from visitar(no.target, em_laco)
            yield from visitar(no.iter, em_laco)
            dentro = em_laco or not _iteravel_com_teto(no.iter)
            for filho in no.body + no.orelse:
                yield from visitar(filho, dentro)
            return
        if isinstance(no, ast.While):
            yield from visitar(no.test, em_laco)
            for filho in no.body + no.orelse:
                yield from visitar(filho, True)
            return
        if isinstance(no, COMPREENSOES):
            dentro = em_laco or not all(
                _iteravel_com_teto(g.iter) for g in no.generators
            )
            for gerador in no.generators:
                yield from visitar(gerador.iter, em_laco)
                for condicao in gerador.ifs:
                    yield from visitar(condicao, dentro)
            for nome in ("elt", "key", "value"):
                if hasattr(no, nome):
                    yield from visitar(getattr(no, nome), dentro)
            return
        if isinstance(no, ast.If) and _cita_teto(no.test):
            yield from visitar(no.test, em_laco)
            for filho in no.body:
                yield from visitar(filho, False)
            for filho in no.orelse:
                yield from visitar(filho, em_laco)
            return
        for filho in ast.iter_child_nodes(no):
            if not isinstance(filho, DEFINICOES):
                yield from visitar(filho, em_laco)

    for no in raiz.body if isinstance(raiz, DEFINICOES) else [raiz]:
        yield from visitar(no, False)


def _funcoes_que_registram(arvore: ast.AST) -> set[str]:
    """Funções que chamam o logger (ou outra destas) fora de um if com teto."""
    funcoes = [
        no
        for no in ast.walk(arvore)
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    registram: set[str] = set()
    mudou = True
    while mudou:
        mudou = False
        for funcao in funcoes:
            if funcao.name in registram:
                continue
            for chamada in _logs_sem_teto(funcao):
                if _eh_log(chamada) or _nome(chamada.func) in registram:
                    registram.add(funcao.name)
                    mudou = True
                    break
    return registram


def _logs_sem_teto(raiz: ast.AST):
    """Chamadas da função que não estão sob um if com teto."""

    def visitar(no: ast.AST):
        if isinstance(no, ast.Call):
            yield no
        if isinstance(no, ast.If) and _cita_teto(no.test):
            yield from visitar(no.test)
            for filho in no.orelse:
                yield from visitar(filho)
            return
        for filho in ast.iter_child_nodes(no):
            if not isinstance(filho, DEFINICOES):
                yield from visitar(filho)

    for no in raiz.body:
        yield from visitar(no)


def violacoes_log_em_laco(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    registram = _funcoes_que_registram(arvore)
    escopos = [arvore] + [
        no
        for no in ast.walk(arvore)
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    achados = []
    for escopo in escopos:
        for chamada, em_laco in _logs_em_contexto(escopo):
            nome = _nome(chamada.func)
            if em_laco and (_eh_log(chamada) or nome in registram):
                achados.append((chamada, "log em laço sem teto", nome))
    return achados


def _uso_aceito_do_erro(no: ast.Name, pais: dict) -> bool:
    pai = pais.get(no)
    if isinstance(pai, ast.Attribute) and pai.attr == "motivo":
        return True
    if isinstance(pai, ast.Call) and no in pai.args:
        if _nome(pai.func) in DESCRITORES_DE_ERRO:
            return True
        avo = pais.get(pai)
        return (
            _nome(pai.func) == "type"
            and isinstance(avo, ast.Attribute)
            and avo.attr == "__name__"
        )
    return False


def violacoes_erro_no_log(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    pais = {
        filho: pai for pai in ast.walk(arvore) for filho in ast.iter_child_nodes(pai)
    }
    achados = []
    for no in ast.walk(arvore):
        if not _eh_log(no):
            continue
        if no.func.attr == "exception":
            achados.append((no, "exceção no log", _nome(no.func)))
        for chave in no.keywords:
            if chave.arg in ("exc_info", "stack_info") and not (
                isinstance(chave.value, ast.Constant) and not chave.value.value
            ):
                achados.append((no, "exceção no log", chave.arg))
        manipuladores = []
        ancestral = pais.get(no)
        while ancestral is not None and not isinstance(ancestral, DEFINICOES):
            if isinstance(ancestral, ast.ExceptHandler) and ancestral.name:
                manipuladores.append(ancestral.name)
            ancestral = pais.get(ancestral)
        argumentos = no.args + [k.value for k in no.keywords]
        for argumento in argumentos:
            for nome in ast.walk(argumento):
                if (
                    isinstance(nome, ast.Name)
                    and nome.id in manipuladores
                    and not _uso_aceito_do_erro(nome, pais)
                ):
                    achados.append((no, "exceção no log", nome.id))
    return achados


def _motivo_montado(no: ast.AST) -> bool:
    if isinstance(no, (ast.JoinedStr, ast.BinOp)):
        return True
    if isinstance(no, ast.Call):
        metodo = no.func.attr if isinstance(no.func, ast.Attribute) else None
        return _nome(no.func) in ("str", "repr", "format") or metodo in (
            "format",
            "join",
        )
    return False


def _argumento(chamada: ast.Call, posicao: int, nome: str) -> ast.AST | None:
    if posicao < len(chamada.args):
        return chamada.args[posicao]
    chave = _palavra_chave(chamada, nome)
    return chave.value if chave else None


def violacoes_motivo(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """Motivo montado em tempo de execução, direto ou por função que o repassa."""
    posicoes = {classe: (i, "motivo") for classe, i in MOTIVOS.items()}
    funcoes = [n for n in ast.walk(arvore) if isinstance(n, ast.FunctionDef)]
    mudou = True
    while mudou:
        mudou = False
        for funcao in funcoes:
            if funcao.name in posicoes:
                continue
            parametros = [a.arg for a in funcao.args.args]
            for chamada in ast.walk(funcao):
                if not isinstance(chamada, ast.Call):
                    continue
                alvo = posicoes.get(_nome(chamada.func).rpartition(".")[2])
                valor = alvo and _argumento(chamada, *alvo)
                if isinstance(valor, ast.Name) and valor.id in parametros:
                    posicoes[funcao.name] = (parametros.index(valor.id), valor.id)
                    mudou = True
                    break
    achados = []
    for chamada in ast.walk(arvore):
        if not isinstance(chamada, ast.Call):
            continue
        nome = _nome(chamada.func).rpartition(".")[2]
        if nome in posicoes:
            valor = _argumento(chamada, *posicoes[nome])
            if valor is not None and _motivo_montado(valor):
                achados.append((chamada, "motivo não constante", nome))
    return achados


def _eh_dois(no: ast.AST | None) -> bool:
    return isinstance(no, ast.Constant) and no.value == 2 and type(no.value) is int


def violacoes_codigo_dois(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """O código 2 ("concluído com rejeições") só sai da função executar."""
    pais = {
        filho: pai for pai in ast.walk(arvore) for filho in ast.iter_child_nodes(pai)
    }
    achados = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Return) and _eh_dois(no.value):
            forma = "return 2"
        elif isinstance(no, ast.Call) and _nome(no.func) in (
            "sys.exit",
            "exit",
            "SystemExit",
            "os._exit",
        ):
            if not (no.args and _eh_dois(no.args[0])):
                continue
            forma = f"{_nome(no.func)}(2)"
        else:
            continue
        funcao = pais.get(no)
        while funcao is not None and not isinstance(funcao, DEFINICOES):
            funcao = pais.get(funcao)
        if getattr(funcao, "name", None) != "executar":
            achados.append((no, "código 2 fora do executar", forma))
    return achados


def violacoes_segredo_no_repr(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    achados = []
    for classe in ast.walk(arvore):
        if not isinstance(classe, ast.ClassDef) or not any(
            _nome(d.func if isinstance(d, ast.Call) else d).endswith("dataclass")
            for d in classe.decorator_list
        ):
            continue
        for campo in classe.body:
            if not (
                isinstance(campo, ast.AnnAssign)
                and isinstance(campo.target, ast.Name)
                and NOME_DE_SEGREDO.search(campo.target.id)
            ):
                continue
            valor = campo.value
            repr_ = (
                _palavra_chave(valor, "repr")
                if isinstance(valor, ast.Call) and _nome(valor.func).endswith("field")
                else None
            )
            if not (
                repr_
                and isinstance(repr_.value, ast.Constant)
                and repr_.value.value is False
            ):
                achados.append((campo, "segredo sem repr=False", campo.target.id))
    return achados


def _eh_nucleo(arquivo: str) -> bool:
    return not arquivo.startswith("web/") and arquivo != "mcp_server.py"


def _modulos_importados(no: ast.Import | ast.ImportFrom) -> list[str]:
    """Nomes completos, sem o prefixo ops_report: from . import web vira web."""
    if isinstance(no, ast.Import):
        nomes = [a.name for a in no.names]
    else:
        base = no.module or ""
        nomes = [base] + [f"{base}.{a.name}".strip(".") for a in no.names]
    return [n.removeprefix("ops_report.") for n in nomes if n and n != "ops_report"]


def _nao_e_falso(no: ast.AST) -> bool:
    return not (isinstance(no, ast.Constant) and no.value is False)


def violacoes_debug(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """debug ligado no Flask: app.run(debug=...), config["DEBUG"], app.debug.

    Só o literal False passa; variável também é acusada, porque o valor
    pode vir ligado de fora.
    """
    achados = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call):
            chave = _palavra_chave(no, "debug") or _palavra_chave(no, "DEBUG")
            if chave is not None and _nao_e_falso(chave.value):
                achados.append((no, "debug ligado", _nome(no.func)))
        elif isinstance(no, ast.Dict):
            for chave, valor in zip(no.keys, no.values):
                if (
                    isinstance(chave, ast.Constant)
                    and chave.value == "DEBUG"
                    and _nao_e_falso(valor)
                ):
                    achados.append((no, "debug ligado", "DEBUG"))
        elif isinstance(no, (ast.Assign, ast.AnnAssign)):
            alvos = no.targets if isinstance(no, ast.Assign) else [no.target]
            for alvo in alvos:
                eh_debug = (
                    isinstance(alvo, ast.Attribute) and alvo.attr == "debug"
                ) or (
                    isinstance(alvo, ast.Subscript)
                    and isinstance(alvo.slice, ast.Constant)
                    and alvo.slice.value == "DEBUG"
                )
                if eh_debug and no.value is not None and _nao_e_falso(no.value):
                    achados.append((no, "debug ligado", "DEBUG"))
    return achados


def violacoes_host(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """Servidor só escuta em 127.0.0.1, escrito como literal.

    O host posicional de app.run conta quando é texto ou nome com "host";
    assim subprocess.run([...]) e asyncio.run(main()) não são confundidos.
    """
    achados = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        nome = _nome(no.func)
        if nome.rpartition(".")[2] in SERVIDORES_WSGI:
            # O padrão do waitress é 0.0.0.0: o host é obrigatório e listen,
            # que troca o host, é proibido.
            host = _palavra_chave(no, "host")
            if (
                host is None
                or not isinstance(host.value, ast.Constant)
                or host.value.value != HOST_PERMITIDO
                or _palavra_chave(no, "listen") is not None
            ):
                achados.append((no, "host fora do loopback", nome))
            continue
        if nome.rpartition(".")[2] not in ("run", "run_simple", "make_server"):
            continue
        host = _palavra_chave(no, "host")
        host = host.value if host else None
        if host is None and no.args:
            primeiro = no.args[0]
            if (
                isinstance(primeiro, ast.Constant) and isinstance(primeiro.value, str)
            ) or "host" in _nome(primeiro).lower():
                host = primeiro
        if host is not None and not (
            isinstance(host, ast.Constant) and host.value == HOST_PERMITIDO
        ):
            achados.append((no, "host fora do loopback", nome))
    return achados


def _cita_segredo(no: ast.AST) -> bool:
    """Operando que é ou lê um segredo: token, config.token, cfg["TOKEN"],
    headers.get("Authorization"). Texto literal sozinho não conta."""
    if isinstance(no, (ast.Constant, ast.Compare, ast.BoolOp)) or (
        isinstance(no, ast.UnaryOp) and isinstance(no.op, ast.Not)
    ):
        return False
    if isinstance(no, ast.Call) and _nome(no.func) in ("len", "bool", "type"):
        return False
    for parte in ast.walk(no):
        if isinstance(parte, ast.Name):
            texto = parte.id
        elif isinstance(parte, ast.Attribute):
            texto = parte.attr
        elif isinstance(parte, ast.Constant) and isinstance(parte.value, str):
            texto = parte.value
        else:
            continue
        if SEGREDO_COMPARADO.search(texto):
            return True
    return False


def violacoes_token_com_igual(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """== e != param no primeiro byte diferente: o tempo revela o prefixo."""
    achados = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Compare):
            continue
        operandos = [no.left, *no.comparators]
        for i, operador in enumerate(no.ops):
            if isinstance(operador, (ast.Eq, ast.NotEq)) and (
                _cita_segredo(operandos[i]) or _cita_segredo(operandos[i + 1])
            ):
                achados.append((no, "segredo comparado sem compare_digest", "=="))
                break
    return achados


def violacoes_sql_montado(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """SQL é texto fixo; valores vão nos parâmetros (?), nunca no texto."""
    achados = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        nome = _nome(no.func)
        if nome.rpartition(".")[2] not in ("execute", "executemany", "executescript"):
            continue
        sql = _argumento(no, 0, "sql")
        if sql is not None and _motivo_montado(sql):
            achados.append((no, "SQL montado", nome))
    return achados


def violacoes_cliente_http(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """Cliente HTTP confere o certificado e não segue redirecionamento.

    verify só aceita o literal True; requests.<método> e sessao.<método> exigem
    allow_redirects=False escrito, porque o padrão do requests é seguir e um
    redirecionamento levaria o token para outro destino.
    """
    achados = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call):
            nome = _nome(no.func)
            verify = _palavra_chave(no, "verify")
            if verify is not None and not (
                isinstance(verify.value, ast.Constant) and verify.value.value is True
            ):
                achados.append((no, "verify desligado", nome))
            seguir = _palavra_chave(no, "follow_redirects")
            if seguir is not None and _nao_e_falso(seguir.value):
                achados.append((no, "redirecionamento seguido", nome))
            if (
                nome.startswith(("requests.", "sessao."))
                and nome.rpartition(".")[2] in HTTP
            ):
                redirecionar = _palavra_chave(no, "allow_redirects")
                if redirecionar is None or _nao_e_falso(redirecionar.value):
                    achados.append((no, "redirecionamento seguido", nome))
        elif isinstance(no, (ast.Assign, ast.AnnAssign)):
            alvos = no.targets if isinstance(no, ast.Assign) else [no.target]
            for alvo in alvos:
                if (
                    isinstance(alvo, ast.Attribute)
                    and alvo.attr == "verify"
                    and not (
                        isinstance(no.value, ast.Constant) and no.value.value is True
                    )
                ):
                    achados.append((no, "verify desligado", "verify"))
    return achados


def _escape_ligado(no: ast.AST | None) -> bool:
    if isinstance(no, ast.Constant):
        return no.value is True
    return isinstance(no, ast.Call) and _nome(no.func).endswith("select_autoescape")


def violacoes_jinja(arvore: ast.AST) -> list[tuple[ast.AST, str, str]]:
    """Jinja sempre com autoescape; HTML nunca montado no código.

    autoescape só aceita o literal True ou select_autoescape(...). Markup()
    marca texto como seguro e render_template_string compila texto como
    template: os dois abrem caminho para dado externo virar HTML ativo.
    """
    achados = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call):
            nome = _nome(no.func)
            ultimo = nome.rpartition(".")[2]
            chave = _palavra_chave(no, "autoescape")
            if chave is not None and not _escape_ligado(chave.value):
                achados.append((no, "autoescape desligado", nome))
            if ultimo == "Markup":
                achados.append((no, "Markup em código", nome))
            if ultimo == "render_template_string":
                achados.append((no, "render_template_string", nome))
        elif isinstance(no, ast.Dict):
            for chave, valor in zip(no.keys, no.values):
                if (
                    isinstance(chave, ast.Constant)
                    and chave.value == "autoescape"
                    and not _escape_ligado(valor)
                ):
                    achados.append((no, "autoescape desligado", "autoescape"))
        elif isinstance(no, (ast.Assign, ast.AnnAssign)):
            alvos = no.targets if isinstance(no, ast.Assign) else [no.target]
            for alvo in alvos:
                if (
                    isinstance(alvo, ast.Attribute)
                    and alvo.attr == "autoescape"
                    and not _escape_ligado(no.value)
                ):
                    achados.append((no, "autoescape desligado", "autoescape"))
    return achados


SAFE_NO_TEMPLATE = re.compile(r"\|\s*safe\b|\{%-?\s*filter\s+safe\b")
AUTOESCAPE_DESLIGADO = re.compile(r"\{%-?\s*autoescape\s+false\b", re.IGNORECASE)


def violacoes_template(caminho: str, texto: str) -> list[str]:
    """Template Jinja sem |safe e sem bloco que desligue o autoescape."""
    achados = []
    for numero, linha in enumerate(texto.splitlines(), 1):
        if SAFE_NO_TEMPLATE.search(linha):
            achados.append(f"{caminho}:{numero}: |safe")
        if AUTOESCAPE_DESLIGADO.search(linha):
            achados.append(f"{caminho}:{numero}: autoescape desligado no template")
    return achados


# A CSP do painel não tem 'unsafe-inline': estilo e código inline quebrariam a
# página e dariam motivo para afrouxá-la. Tudo vem de 'self'.
# Única forma aceita de <script>: vazio, com src de static/js, no template
# (url_for) ou já renderizado.
SCRIPT_LOCAL = re.compile(
    r"<script src=\"(?:\{\{ url_for\('painel\.static', filename='js/[a-z]+\.js'\) \}\}"
    r'|/painel/static/js/[a-z]+\.js)"></script>'
)
REGRAS_DE_INTERFACE = (
    (re.compile(r"<\s*style\b", re.IGNORECASE), "<style>"),
    (re.compile(r"<\s*script\b", re.IGNORECASE), "<script>"),
    (re.compile(r"\sstyle\s*=", re.IGNORECASE), "style inline"),
    (re.compile(r"\son[a-z]+\s*=", re.IGNORECASE), "atributo on*"),
    (
        re.compile(
            r"https?://|(?:src|href)\s*=\s*[\"']?//|url\(\s*[\"']?//", re.IGNORECASE
        ),
        "URL externa",
    ),
    (re.compile(r"javascript:", re.IGNORECASE), "javascript:"),
    (re.compile(r"@import\b", re.IGNORECASE), "@import"),
)
# Namespace obrigatório do SVG; é identificador, o navegador não o busca.
NAMESPACE_SVG = re.compile(r'\sxmlns(?::[a-z]+)?="http://www\.w3\.org/[^"]*"')
EXTENSOES_DE_INTERFACE = (".html", ".svg", ".css")
PASTA_JS = "web/static/js"
# Dado entra na página só por textContent; nada monta HTML nem código com texto.
# Vale até em comentário e em acesso por colchetes: a palavra basta.
REGRAS_DE_JS = (
    (re.compile(r"\b(?:inner|outer)HTML\b"), "innerHTML/outerHTML"),
    (re.compile(r"\binsertAdjacentHTML\b"), "insertAdjacentHTML"),
    (
        re.compile(
            r"\b(?:setHTML(?:Unsafe)?|parseHTMLUnsafe|createContextualFragment"
            r"|DOMParser|srcdoc)\b"
        ),
        "HTML a partir de texto",
    ),
    (re.compile(r"\beval\b"), "eval"),
    (re.compile(r"\bFunction\s*\("), "new Function"),
    (re.compile(r"\bdocument\s*\.\s*write(?:ln)?\b"), "document.write"),
    # O primeiro argumento precisa ser função escrita ali: texto e variável não.
    (
        re.compile(r"\bset(?:Timeout|Interval)\b(?!\s*\(\s*(?:\(|function\b|async\b))"),
        "setTimeout/setInterval com texto",
    ),
    (re.compile(r"\.\s*style\b|\bcssText\b|[\"'`]style[\"'`]"), "estilo inline"),
    (re.compile(r"https?://|[\"'`]//"), "URL externa"),
    (re.compile(r"\bimport\b|\bimportScripts\b"), "import"),
)


def violacoes_interface(caminho: str, texto: str) -> list[str]:
    """HTML, SVG e CSS sem estilo ou script inline, on*, @import nem URL externa."""
    achados = violacoes_template(caminho, texto) if caminho.endswith(".html") else []
    for numero, linha in enumerate(texto.splitlines(), 1):
        linha = NAMESPACE_SVG.sub("", linha)
        if caminho.endswith(".html"):
            linha = SCRIPT_LOCAL.sub("", linha)
        for padrao, regra in REGRAS_DE_INTERFACE:
            if padrao.search(linha):
                achados.append(f"{caminho}:{numero}: {regra}")
    return achados


def violacoes_da_interface(pacote: Path) -> list[str]:
    """Aplica as regras a todo .html, .svg e .css do pacote (templates e static)."""
    achados = []
    for caminho in sorted(pacote.rglob("*")):
        if caminho.suffix in EXTENSOES_DE_INTERFACE:
            nome = caminho.relative_to(pacote).as_posix()
            achados += violacoes_interface(nome, caminho.read_text("utf-8"))
    return achados


def violacoes_js(caminho: str, texto: str) -> list[str]:
    """Busca no texto inteiro: a chamada pode estar quebrada em várias linhas."""
    return [
        f"{caminho}:{texto.count(chr(10), 0, achado.start()) + 1}: {regra}"
        for padrao, regra in REGRAS_DE_JS
        for achado in padrao.finditer(texto)
    ]


def violacoes_do_js(pacote: Path) -> list[str]:
    """Script só em static/js, com extensão .js e sem nenhuma API proibida."""
    achados = []
    for caminho in sorted(pacote.rglob("*")):
        if not caminho.is_file():
            continue
        nome = caminho.relative_to(pacote).as_posix()
        na_pasta = nome.startswith(f"{PASTA_JS}/")
        if na_pasta != (caminho.suffix in (".js", ".mjs", ".cjs")):
            achados.append(f"{nome}: script fora de {PASTA_JS} ou arquivo estranho lá")
        elif na_pasta:
            achados += violacoes_js(nome, caminho.read_text("utf-8"))
    return achados


def violacoes_codigo(arquivo: str, fonte: str) -> list[str]:
    """Lista "arquivo:linha: regra (chamada)" de cada violação no código-fonte."""
    achados = []

    def acusar(no: ast.AST, regra: str, chamada: str) -> None:
        achados.append(f"{arquivo}:{no.lineno}: {regra} ({chamada})")

    arvore = ast.parse(fonte)
    gravacoes = {
        item.optional_vars.id
        for no in ast.walk(arvore)
        if isinstance(no, (ast.With, ast.AsyncWith))
        for item in no.items
        if isinstance(item.context_expr, ast.Call)
        and _nome(item.context_expr.func).rpartition(".")[2] == "gravacao_atomica"
        and isinstance(item.optional_vars, ast.Name)
    }
    for no, regra, chamada in (
        violacoes_log_em_laco(arvore)
        + violacoes_erro_no_log(arvore)
        + violacoes_motivo(arvore)
        + violacoes_codigo_dois(arvore)
        + violacoes_segredo_no_repr(arvore)
        + violacoes_debug(arvore)
        + violacoes_host(arvore)
        + violacoes_token_com_igual(arvore)
        + violacoes_sql_montado(arvore)
        + violacoes_cliente_http(arvore)
        + violacoes_jinja(arvore)
    ):
        acusar(no, regra, chamada)
    for no in ast.walk(arvore):
        if isinstance(no, (ast.Import, ast.ImportFrom)):
            modulos = [a.name for a in no.names] + [getattr(no, "module", "") or ""]
            if any(m.split(".")[0] == "pickle" for m in modulos):
                acusar(no, "pickle", "import")
            if arquivo != UNICO_COM_RANDOM and any(
                m.split(".")[0] == "random" for m in modulos
            ):
                acusar(no, "random fora do gerador", "import")
            if _eh_nucleo(arquivo):
                for modulo in _modulos_importados(no):
                    if modulo.split(".")[0] in FORA_DO_NUCLEO:
                        acusar(no, "núcleo importa web", modulo)
            continue
        if isinstance(no, ast.Assert):
            acusar(no, "assert no pacote", "assert")
            continue
        if not isinstance(no, ast.Call):
            continue
        nome = _nome(no.func)
        metodo = no.func.attr if isinstance(no.func, ast.Attribute) else None
        if arquivo != UNICO_COM_ARQUIVO and (arquivo, nome) not in EXCECOES_ARQUIVO:
            if (
                nome in CHAMADAS_DE_ARQUIVO
                or metodo in METODOS_DE_ARQUIVO
                or nome.split(".")[0] in MODULOS_DE_ARQUIVO
            ):
                acusar(no, "arquivo fora de arquivos.py", nome)
        if metodo == "mkdir" and _palavra_chave(no, "mode") is None:
            acusar(no, "mkdir sem mode", nome)
        pais_criadas = _palavra_chave(no, "parents")
        if (
            arquivo != UNICO_COM_ARQUIVO
            and metodo == "mkdir"
            and pais_criadas is not None
            and not (
                isinstance(pais_criadas.value, ast.Constant)
                and not pais_criadas.value.value
            )
        ):
            acusar(no, "mkdir(parents=True) fora de arquivos.py", nome)
        if (
            arquivo != UNICO_COM_ARQUIVO
            and metodo == "save"
            and not (
                no.args
                and isinstance(no.args[0], ast.Name)
                and no.args[0].id in gravacoes
            )
        ):
            acusar(no, "save fora de gravacao_atomica", nome)
        shell = _palavra_chave(no, "shell")
        if shell is not None and not (
            isinstance(shell.value, ast.Constant) and shell.value.value is False
        ):
            acusar(no, "shell=True", nome)
        if nome in PROIBIDAS or nome.split(".")[0] == "pickle":
            acusar(no, "chamada proibida", nome)
        ultimo = nome.rpartition(".")[2]
        if ultimo in SMTP:
            if _palavra_chave(no, "local_hostname") is None:
                acusar(no, "SMTP sem local_hostname", nome)
        if nome in IDENTIDADE_DA_MAQUINA or nome.endswith(
            (".gethostname", ".getfqdn", ".gethostbyaddr")
        ):
            acusar(no, "identidade da máquina", nome)
        if ultimo == "make_msgid" and _palavra_chave(no, "domain") is None:
            acusar(no, "identidade da máquina", nome)
        if _palavra_chave(no, "timeout") is None and (
            ultimo in SMTP
            or ultimo == "urlopen"
            or (nome.startswith("subprocess.") and ultimo in SUBPROCESSO)
            or (nome.startswith(("requests.", "sessao.", "httpx.")) and ultimo in HTTP)
        ):
            acusar(no, "sem timeout", nome)
    return achados


def violacoes_texto(caminho: str, texto: str) -> list[str]:
    achados = []
    for numero, linha in enumerate(texto.splitlines(keepends=True), 1):
        for caractere in linha:
            if caractere in CONTROLES_PERMITIDOS:
                continue
            if unicodedata.category(caractere) in CATEGORIAS_PROIBIDAS:
                achados.append(f"{caminho}:{numero}: U+{ord(caractere):04X}")
    return achados


def arquivos_versionados() -> list[Path]:
    saida = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z"], cwd=RAIZ, capture_output=True, check=True
    ).stdout
    return [RAIZ / nome for nome in saida.decode().split("\0") if nome]


def violacoes_do_pacote(pacote: Path) -> list[str]:
    """Aplica as regras a todo .py do pacote, subpacotes incluídos (web/)."""
    achados = []
    for caminho in sorted(pacote.rglob("*.py")):
        nome = caminho.relative_to(pacote).as_posix()
        achados += violacoes_codigo(nome, caminho.read_text("utf-8"))
    return achados


IGNORADO_GITLEAKS = re.compile(r"([0-9a-f]{40}):([^:\s]+):([a-z0-9-]+):([0-9]+)")
# Exceção do Gitleaks só para teste ou para o próprio arquivo de exceções:
# segredo achado em código ou configuração é corrigido, não ignorado.
LUGARES_IGNORAVEIS = ("tests/", ".gitleaksignore")


def violacoes_gitleaksignore(texto: str, existe) -> list[str]:
    """Cada exceção: commit, arquivo, regra e linha exatos, com comentário antes.

    existe(commit, arquivo) diz se o arquivo existe naquele commit; uma linha
    com caminho curinga, sem commit ou fora dos lugares permitidos é acusada.
    """
    achados = []
    anterior = ""
    for numero, linha in enumerate(texto.splitlines(), 1):
        linha = linha.strip()
        if linha and not linha.startswith("#"):
            casou = IGNORADO_GITLEAKS.fullmatch(linha)
            if not casou:
                achados.append(f"{numero}: formato inválido")
            elif not anterior.startswith("#") or len(anterior) < 10:
                achados.append(f"{numero}: sem comentário de justificativa")
            elif not casou[2].startswith(LUGARES_IGNORAVEIS):
                achados.append(f"{numero}: exceção fora de tests/")
            elif not existe(casou[1], casou[2]):
                achados.append(f"{numero}: commit ou arquivo inexistente")
        anterior = linha
    return achados


# Quem só mostra o histórico: do módulo db, usa só o que está nesta lista.
SO_LEITURA = ("web/painel.py", "mcp_server.py")
LEITURA_DO_BANCO = frozenset(
    {
        "MAX_GRUPOS",
        "MAX_LIMITE",
        "agrupar_rejeicoes",
        "buscar_execucao",
        "conectar_leitura",
        "conectar_lista",
        "contar_por_status",
        "execucoes_recentes",
        "inteiro_lido",
        "listar_execucoes",
        "motivos_frequentes",
        "resumir_execucoes",
    }
)


def violacoes_so_leitura(arquivo: str, fonte: str) -> list[str]:
    """Painel e MCP só leem: nada de db fora da lista, sqlite3.connect nem SQL."""
    achados = []
    for no in ast.walk(ast.parse(fonte)):
        uso = None
        if isinstance(no, ast.ImportFrom):
            if no.module == "ops_report.web.db":
                uso = "from ops_report.web.db import"
            elif no.module == "sqlite3":
                uso = "from sqlite3 import"
            elif no.module == "ops_report.web" and any(
                a.name == "db" and a.asname for a in no.names
            ):
                uso = "db com outro nome"
        elif isinstance(no, ast.Import):
            if any(a.name == "ops_report.web.db" or a.asname for a in no.names):
                uso = "import com outro nome"
        elif isinstance(no, ast.Attribute):
            nome = _nome(no)
            if nome.startswith("db.") and nome[3:] not in LEITURA_DO_BANCO:
                uso = nome
            elif nome == "sqlite3.connect" or no.attr.startswith("execute"):
                uso = nome or no.attr
        elif isinstance(no, ast.Call) and _nome(no.func) == "getattr":
            uso = "getattr"
        if uso:
            achados.append(f"{arquivo}:{no.lineno}: painel só lê ({uso})")
    return achados


# Do módulo db, o que uma rota pode usar sem que isso seja gravar. O resto conta
# como gravação: função nova do db já nasce acusada.
SEM_GRAVAR = LEITURA_DO_BANCO | {
    "BUSY_TIMEOUT_ENVIO_MS",
    "BancoInvalido",
    "CAMPOS_HEALTH",
    "CONTAGENS",
    "ConteudoRepetido",
    "HistoricoCheio",
    "MAX_EXECUCOES_ENVIO",
    "RunIdRepetido",
    "banco_ocupado",
}
ROTAS_QUE_GRAVAM = {
    "web/app.py: POST /reports",
    "web/envio.py: POST /enviar",
}
DECORADORES_DE_ROTA = frozenset({"get", "post", "put", "patch", "delete", "route"})
GANCHOS = frozenset(
    {
        "before_request",
        "before_app_request",
        "after_request",
        "after_app_request",
        "teardown_request",
        "teardown_app_request",
        "errorhandler",
    }
)
FUNCAO = (ast.FunctionDef, ast.AsyncFunctionDef)


def _corpo_proprio(funcao: ast.AST):
    """Nós da função sem entrar nas funções definidas dentro dela."""
    pendentes = list(funcao.body)
    while pendentes:
        no = pendentes.pop()
        if not isinstance(no, FUNCAO):
            yield no
            pendentes.extend(ast.iter_child_nodes(no))


def _metodos_da_rota(decorador: ast.Call) -> list[str]:
    if decorador.func.attr != "route":
        return [decorador.func.attr.upper()]
    for argumento in decorador.keywords:
        if argumento.arg == "methods":
            try:
                return [metodo.upper() for metodo in ast.literal_eval(argumento.value)]
            except ValueError:
                return ["?"]
    return ["GET"]


def rotas_ast_que_gravam(arquivo: str, fonte: str) -> set[str]:
    """Rotas e ganchos do arquivo que gravam ou aceitam método de escrita.

    Segue as chamadas entre funções do próprio arquivo: uma rota que grave por
    meio de uma auxiliar também aparece.
    """
    arvore = ast.parse(fonte)
    funcoes = {no.name: no for no in ast.walk(arvore) if isinstance(no, FUNCAO)}
    gravadores = {
        apelido.asname or apelido.name
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and no.module == "ops_report.web.db"
        for apelido in no.names
        if apelido.name not in SEM_GRAVAR
    }

    def grava(nome: str, vistas: set[str]) -> bool:
        if nome in vistas:
            return False
        vistas.add(nome)
        for no in _corpo_proprio(funcoes[nome]):
            if isinstance(no, ast.Attribute):
                usado = _nome(no)
                if usado.startswith("db.") and usado[3:] not in SEM_GRAVAR:
                    return True
                if usado == "sqlite3.connect" or no.attr.startswith("execute"):
                    return True
            elif isinstance(no, ast.Name):
                if no.id in gravadores or no.id in ("getattr", "db") and _solto(no):
                    return True
                if no.id in funcoes and grava(no.id, vistas):
                    return True
        return False

    # "db" só pode aparecer como db.alguma_coisa; solto, escaparia da lista.
    de_atributo = {
        id(no.value) for no in ast.walk(arvore) if isinstance(no, ast.Attribute)
    }

    def _solto(no: ast.Name) -> bool:
        return id(no) not in de_atributo

    achados = set()
    for no in ast.walk(arvore):
        if isinstance(no, (ast.Import, ast.ImportFrom)) and any(
            a.asname and a.name in ("db", "ops_report.web.db") for a in no.names
        ):
            achados.add(f"{arquivo}: db com outro nome")
        if isinstance(no, ast.Attribute) and no.attr == "add_url_rule":
            achados.add(f"{arquivo}: add_url_rule")
        if not isinstance(no, FUNCAO):
            continue
        for decorador in no.decorator_list:
            alvo = decorador.func if isinstance(decorador, ast.Call) else decorador
            if not isinstance(alvo, ast.Attribute):
                continue
            if alvo.attr in GANCHOS and grava(no.name, set()):
                achados.add(f"{arquivo}: {alvo.attr} {no.name}")
            elif alvo.attr in DECORADORES_DE_ROTA and isinstance(decorador, ast.Call):
                caminho = ast.literal_eval(decorador.args[0])
                for metodo in _metodos_da_rota(decorador):
                    if metodo not in METODOS_DE_LEITURA or grava(no.name, set()):
                        achados.add(f"{arquivo}: {metodo} {caminho}")
    return achados


def _existe_no_git(commit: str, arquivo: str) -> bool:
    resultado = subprocess.run(  # nosec B603 B607
        ["git", "cat-file", "-e", f"{commit}:{arquivo}"],
        cwd=RAIZ,
        capture_output=True,
    )
    return resultado.returncode == 0


class TesteInvariantesDoCodigo(unittest.TestCase):
    def test_codigo_do_pacote_respeita_as_regras(self):
        achados = violacoes_do_pacote(PACOTE)
        self.assertEqual(achados, [], "\n" + "\n".join(achados))

    def test_painel_e_mcp_so_leem(self):
        for nome in SO_LEITURA:
            fonte = (PACOTE / nome).read_text("utf-8")
            self.assertEqual(violacoes_so_leitura(nome, fonte), [])
            self.assertIn("db.conectar_leitura(", fonte)

    def test_templates_do_pacote_respeitam_as_regras(self):
        achados = violacoes_da_interface(PACOTE)
        self.assertEqual(achados, [], "\n" + "\n".join(achados))

    def test_js_do_pacote_nao_usa_api_proibida(self):
        achados = violacoes_do_js(PACOTE)
        self.assertEqual(achados, [], "\n" + "\n".join(achados))

    def test_regras_de_template_alcancam_subpastas(self):
        with tempfile.TemporaryDirectory() as pasta:
            templates = Path(pasta) / "web" / "templates"
            templates.mkdir(parents=True)
            (templates / "base.html").write_text("{{ x|safe }}\n", encoding="utf-8")
            achados = violacoes_da_interface(Path(pasta))
        self.assertEqual(achados, ["web/templates/base.html:1: |safe"])

    def test_regras_alcancam_subpacotes(self):
        with tempfile.TemporaryDirectory() as pasta:
            subpacote = Path(pasta) / "web"
            subpacote.mkdir()
            (subpacote / "db.py").write_text("eval('1')\n", encoding="utf-8")
            achados = violacoes_do_pacote(Path(pasta))
        self.assertEqual(achados, ["web/db.py:1: chamada proibida (eval)"])

    def test_excecoes_apontam_para_chamadas_que_existem(self):
        for arquivo, chamada in EXCECOES_ARQUIVO:
            fonte = (PACOTE / arquivo).read_text("utf-8")
            self.assertIn(chamada + "(", fonte, f"exceção obsoleta: {arquivo}")

    def test_texto_versionado_sem_caractere_invisivel(self):
        achados = []
        for caminho in arquivos_versionados():
            if not caminho.is_file():
                continue
            try:
                texto = caminho.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                continue
            achados += violacoes_texto(str(caminho.relative_to(RAIZ)), texto)
        self.assertEqual(achados, [], "\n" + "\n".join(achados))


class TesteGitleaksIgnore(unittest.TestCase):
    COMMIT = "0" * 40

    def acusa(self, texto: str, regra: str, existe: bool = True) -> None:
        achados = violacoes_gitleaksignore(texto, lambda _c, _a: existe)
        self.assertTrue(any(regra in a for a in achados), achados)

    def test_arquivo_versionado_respeita_o_formato(self):
        texto = (RAIZ / ".gitleaksignore").read_text("utf-8")
        self.assertEqual(violacoes_gitleaksignore(texto, _existe_no_git), [])

    def test_regras_falham_quando_violadas(self):
        bom = f"# justificativa revisada\n{self.COMMIT}:tests/x.py:generic-api-key:3\n"
        self.assertEqual(violacoes_gitleaksignore(bom, lambda _c, _a: True), [])
        self.acusa(
            "# justificativa revisada\ntests/x.py:generic-api-key:3\n", "formato"
        )
        self.acusa(
            f"# justificativa revisada\n{self.COMMIT}:*:generic-api-key:3\n", "fora"
        )
        self.acusa(f"# justificativa revisada\n{self.COMMIT}:tests/*\n", "formato")
        self.acusa(f"{self.COMMIT}:tests/x.py:generic-api-key:3\n", "comentário")
        self.acusa(
            f"# justificativa revisada\n{self.COMMIT}:ops_report/web/app.py:generic-api-key:3\n",
            "fora de tests/",
        )
        self.acusa(bom, "inexistente", existe=False)


class TesteRegrasFalhamQuandoVioladas(unittest.TestCase):
    """Cada regra acusa um exemplo gravado num arquivo temporário."""

    def acusa(self, fonte: str, regra: str, arquivo: str = "exemplo.py") -> None:
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / arquivo
            caminho.parent.mkdir(exist_ok=True)
            caminho.write_text(fonte, encoding="utf-8")
            achados = violacoes_codigo(arquivo, caminho.read_text("utf-8"))
        self.assertTrue(any(regra in a for a in achados), achados)

    def nao_acusa(self, fonte: str, arquivo: str = "exemplo.py") -> None:
        self.assertEqual(violacoes_codigo(arquivo, fonte), [])

    def test_a_abertura_e_gravacao_fora_de_arquivos(self):
        for fonte in (
            "open('x')",
            "os.open('x', 0)",
            "os.fdopen(3)",
            "Path('x').open()",
            "p.read_text()",
            "p.read_bytes()",
            "p.write_text('a')",
            "p.write_bytes(b'a')",
            "tempfile.mkstemp()",
            "shutil.copy('a', 'b')",
            "io.open('x')",
            "codecs.open('x')",
            "os.stat('x')",
            "os.lstat('x')",
            "os.replace('a', 'b')",
            "os.rename('a', 'b')",
            "os.chmod('x', 0o600)",
            "Path('x').touch()",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "arquivo fora de arquivos.py")
        self.nao_acusa("open('x')", arquivo=UNICO_COM_ARQUIVO)
        self.nao_acusa("os.replace('a', 'b')", arquivo=UNICO_COM_ARQUIVO)

    def test_a2_save_e_mkdir_com_pais_fora_de_arquivos(self):
        for fonte in (
            "imagem.save('saida.jpg', 'JPEG')",
            "imagem.save(caminho)",
            "imagem.save(destino / 'x.jpg')",
            "with open_x(p) as arquivo:\n    imagem.save(arquivo)",
            "imagem.save()",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "save fora de gravacao_atomica")
        self.nao_acusa(
            "with gravacao_atomica(pasta, nome) as arquivo:\n"
            "    imagem.save(arquivo, 'JPEG')"
        )
        self.nao_acusa(
            "with arquivos.gravacao_atomica(pasta, nome) as saida:\n    img.save(saida)"
        )
        for fonte in (
            "Path('x').mkdir(mode=0o750, parents=True)",
            "pasta.mkdir(mode=0o750, exist_ok=True, parents=1)",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "mkdir(parents=True) fora de arquivos.py")
        self.nao_acusa("Path('x').mkdir(mode=0o750, parents=False)")
        self.nao_acusa(
            "Path('x').mkdir(mode=0o750, parents=True)", arquivo=UNICO_COM_ARQUIVO
        )

    def test_b_mkdir_sem_mode(self):
        self.acusa("Path('x').mkdir(parents=True)", "mkdir sem mode")
        self.nao_acusa(
            "Path('x').mkdir(mode=0o750, parents=True)", arquivo=UNICO_COM_ARQUIVO
        )

    def test_c_chamadas_perigosas(self):
        for fonte in (
            "subprocess.run('ls', shell=True)",
            "os.system('ls')",
            "eval('1')",
            "exec('1')",
            "import pickle",
            "pickle.loads(b'')",
            "yaml.load(texto)",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "")
        self.nao_acusa("subprocess.run(['ls'], shell=False, timeout=5)")

    def test_d_smtp_sem_local_hostname(self):
        self.acusa("smtplib.SMTP('h', 25, timeout=5)", "SMTP sem local_hostname")
        self.acusa("SMTP_SSL('h', timeout=5)", "SMTP sem local_hostname")
        self.nao_acusa("smtplib.SMTP('h', 25, local_hostname='exemplo.com', timeout=5)")

    def test_d2_identidade_da_maquina(self):
        regra = "identidade da máquina"
        for fonte in (
            "socket.gethostname()",
            "socket.getfqdn()",
            "gethostname()",
            "socket.gethostbyaddr('127.0.0.1')",
            "platform.node()",
            "platform.uname()",
            "os.uname()",
            "make_msgid()",
            "email.utils.make_msgid(idstring='x')",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra)
        self.nao_acusa("make_msgid(domain='exemplo.com')")

    def test_d3_chamada_externa_sem_timeout(self):
        for fonte in (
            "smtplib.SMTP('h', 25, local_hostname='d')",
            "SMTP_SSL('h', local_hostname='d')",
            "urllib.request.urlopen(url)",
            "urlopen(url)",
            "requests.get(url)",
            "requests.post(url, json=d)",
            "httpx.request('GET', url)",
            "subprocess.run(['ls'])",
            "subprocess.check_output(['ls'])",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "sem timeout")
        for fonte in (
            "smtplib.SMTP('h', 25, local_hostname='d', timeout=10)",
            "urlopen(url, timeout=5)",
            "requests.get(url, timeout=5, allow_redirects=False)",
            "subprocess.run(['ls'], timeout=5)",
            "dados.get('chave')",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte)

    def test_e_caractere_invisivel_em_texto(self):
        exemplos = [
            "\u202e",
            "\u200b",
            "\u2028",
            "\u2029",
            "\ue000",
            "\x07",
            "\U000e0001",
        ]
        for caractere in exemplos:
            with self.subTest(codigo=f"U+{ord(caractere):04X}"):
                with tempfile.TemporaryDirectory() as pasta:
                    caminho = Path(pasta) / "exemplo.md"
                    caminho.write_text(f"a{caractere}b\n", encoding="utf-8")
                    achados = violacoes_texto("exemplo.md", caminho.read_text("utf-8"))
                self.assertEqual(achados, [f"exemplo.md:1: U+{ord(caractere):04X}"])
        self.assertEqual(violacoes_texto("ok.md", "a\tb\r\nc\n"), [])

    def test_f_log_em_laco_sem_teto(self):
        regra = "log em laço sem teto"
        for fonte in (
            "for x in itens:\n    logger.warning('%r', x)",
            "while ler():\n    logger.info('a')",
            "[logger.info('%r', x) for x in itens]",
            "for x in itens:\n    if x:\n        logging.error('a')",
            "def avisar(x):\n    logger.warning('%r', x)\n"
            "for x in itens:\n    avisar(x)",
            "def avisar(x):\n    logger.warning('%r', x)\n"
            "def repassar(x):\n    avisar(x)\n"
            "def f(itens):\n    return [repassar(x) for x in itens]",
            "for x in itens[:n]:\n    logger.info('a')",
            "for i in range(len(itens)):\n    logger.info('a')",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra)
        for fonte in (
            "for x in itens:\n    if n < MAX_LINHAS_LOG:\n        logger.info('a')",
            "def avisar(r, x):\n    if len(r) < MAX_LINHAS_LOG:\n"
            "        logger.warning('%r', x)\n"
            "for x in itens:\n    avisar(r, x)",
            "for t in range(1, TENTATIVAS + 1):\n    logger.warning('a')",
            "for x in itens[:MAX_ITENS]:\n    logger.info('a')",
            "for x in itens:\n    contar(x)\nlogger.info('fim')",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte)

    def test_g_excecao_no_log(self):
        regra = "exceção no log"

        def em_except(chamada: str) -> str:
            return f"try:\n    f()\nexcept Exception as erro:\n    {chamada}"

        for chamada in (
            "logger.warning('%s', erro)",
            "logger.warning('%r', erro)",
            "logger.error('%s', str(erro))",
            "logger.error('%s', repr(erro))",
            "logger.error(f'falhou: {erro}')",
            "logger.error('falhou: ' + str(erro))",
            "logger.info('%s', erro.args[0])",
            "logger.info('%s', outro(erro))",
            "logger.exception('falhou')",
            "logger.error('falhou', exc_info=True)",
            "logger.error('falhou', exc_info=erro)",
        ):
            with self.subTest(chamada=chamada):
                self.acusa(em_except(chamada), regra)
        for chamada in (
            "logger.warning('%s', type(erro).__name__)",
            "logger.warning('%s', erro.motivo)",
            "logger.warning('%s', _descrever(erro))",
            "logger.warning('falhou', exc_info=False)",
        ):
            with self.subTest(chamada=chamada):
                self.nao_acusa(em_except(chamada))

    def test_h_motivo_nao_constante(self):
        regra = "motivo não constante"
        for fonte in (
            "Rejeicao(1, 'placa', v, f'acima de {n}')",
            "Rejeicao(1, 'placa', v, motivo='acima de ' + str(n))",
            "RejeicaoImagem(nome, str(erro))",
            "RejeicaoImagem(nome, 'falha: %s' % tipo)",
            "FalhaTecnica(3, repr(erro))",
            "FalhaTecnica(3, '{}'.format(tipo))",
            "raise ImagemInvalida(f'{nome} inválido')",
            "raise ImagemInvalida(', '.join(partes))",
            "def rejeitar(r, nome, motivo):\n    r.append(RejeicaoImagem(nome, motivo))\n"
            "rejeitar(r, nome, f'erro: {tipo}')",
            "def falhar(r, linha, motivo):\n    r.append(FalhaTecnica(linha, motivo))\n"
            "def repassar(r, motivo):\n    falhar(r, 1, motivo)\n"
            "repassar(r, str(erro))",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra)
        for fonte in (
            "Rejeicao(1, 'placa', f'{v}', 'formato inválido')",
            "RejeicaoImagem(nome, MOTIVO_LIMITE_FOTOS)",
            "raise ImagemInvalida(erro.motivo)",
            "def rejeitar(r, nome, motivo):\n    r.append(RejeicaoImagem(nome, motivo))\n"
            "rejeitar(r, f'{nome}', MOTIVO_INESPERADO)",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte)

    def test_i_codigo_dois_fora_do_executar(self):
        regra = "código 2 fora do executar"
        for fonte in (
            "def main():\n    return 2",
            "def main():\n    sys.exit(2)",
            "raise SystemExit(2)",
            "def executar():\n    def interna():\n        return 2",
            "def main():\n    os._exit(2)",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra)
        for fonte in (
            "def executar():\n    return 2",
            "def executar():\n    sys.exit(2)",
            "def main():\n    return 1",
            "def main():\n    sys.exit(main())",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte)

    def test_j_segredo_sem_repr_false(self):
        regra = "segredo sem repr=False"
        cabecalho = "@dataclass(frozen=True)\nclass C:\n"
        for campo in (
            "    senha: str",
            "    senha: str | None = None",
            "    token_api: str = field(default='')",
            "    smtp_password: str = field(repr=True)",
            "    chave_secreta: bytes = b''",
            "    API_KEY: str = ''",
            "    credencial: str = field(default='', repr=None)",
        ):
            with self.subTest(campo=campo):
                self.acusa(cabecalho + campo, regra)
        self.acusa("@dataclasses.dataclass\nclass C:\n    segredo: str", regra)
        for fonte in (
            cabecalho + "    senha: str | None = field(default=None, repr=False)",
            cabecalho + "    usuario: str",
            "class C:\n    senha: str",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte)

    def test_l_nucleo_importa_web(self):
        for fonte in (
            "import flask\n",
            "from flask import Flask\n",
            "from werkzeug.exceptions import NotFound\n",
            "from ops_report.web import app\n",
            "from ops_report import web\n",
            "from .web.db import conectar\n",
            "from . import mcp_server\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "núcleo importa web", "cli.py")
        self.nao_acusa("from flask import Flask\n", "web/app.py")
        self.nao_acusa("from ops_report.web import db\n", "mcp_server.py")
        self.nao_acusa("from ops_report import models\n", "cli.py")

    def test_m_debug_ligado(self):
        for fonte in (
            "app.run(debug=True)\n",
            "app.run(host='127.0.0.1', debug=modo)\n",
            "create_app({'DEBUG': True})\n",
            "app.config['DEBUG'] = True\n",
            "app.config.update(DEBUG=True)\n",
            "app.debug = True\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "debug ligado", "web/app.py")
        self.nao_acusa("app.run(host='127.0.0.1', debug=False)\n", "web/app.py")
        self.nao_acusa("app.config['DEBUG'] = False\n", "web/app.py")

    def test_n_host_fora_do_loopback(self):
        for fonte in (
            "app.run(host='0.0.0.0')\n",
            "app.run('0.0.0.0', 5000)\n",
            "app.run(host='')\n",
            "app.run(host='192.168.0.10')\n",
            "app.run(host=HOST)\n",
            "app.run(HOST_API)\n",
            "run_simple('::', 5000, app)\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "host fora do loopback", "web/__main__.py")
        for fonte in (
            "waitress.serve(app, port=5000)\n",
            "serve(app, host='0.0.0.0', port=5000)\n",
            "waitress.serve(app, host=HOST)\n",
            "serve(app, host='127.0.0.1', listen='0.0.0.0:5000')\n",
            "create_server(app)\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "host fora do loopback", "web/__main__.py")
        self.nao_acusa(
            "waitress.serve(app, host='127.0.0.1', port=5000)\n", "web/__main__.py"
        )
        self.nao_acusa("app.run(host='127.0.0.1', port=5000)\n", "web/__main__.py")
        self.nao_acusa("asyncio.run(principal())\n", "web/__main__.py")

    def test_o_token_comparado_com_igual(self):
        for fonte in (
            "ok = recebido == token\n",
            "if config.token != enviado: pass\n",
            "if app.config['TOKEN_API'] == valor: pass\n",
            "if request.headers.get('Authorization') == esperado: pass\n",
            "ok = senha == digitada\n",
            "ok = 0 < len(x) and token_api == x\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "segredo comparado sem compare_digest", "web/app.py")
        for fonte in (
            "ok = hmac.compare_digest(recebido.encode(), token.encode())\n",
            "if token is None: pass\n",
            "if len(token) < 32: pass\n",
            "if esquema == 'Bearer': pass\n",
            "if (usuario is None) != (senha is None): pass\n",
            "if len(token) == 0: pass\n",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte, "web/app.py")

    def test_p_sql_montado(self):
        for fonte in (
            "conexao.execute(f'SELECT * FROM runs WHERE run_id = {run_id}')\n",
            "conexao.execute('SELECT * FROM runs WHERE run_id = ' + run_id)\n",
            "conexao.execute('SELECT * FROM runs WHERE run_id = %s' % run_id)\n",
            "conexao.execute('SELECT * FROM {}'.format(tabela))\n",
            "cursor.executemany(f'INSERT INTO {t} VALUES (?)', linhas)\n",
            "conexao.executescript(' '.join(comandos))\n",
            "conexao.execute(sql='DELETE FROM ' + tabela)\n",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "SQL montado", "web/db.py")
        self.nao_acusa(
            "conexao.execute('SELECT * FROM runs WHERE run_id = ?', (run_id,))\n",
            "web/db.py",
        )
        self.nao_acusa("conexao.executescript(SCHEMA)\n", "web/db.py")

    def test_q_cliente_http_sem_verify_ou_com_redirecionamento(self):
        for fonte, regra in (
            (
                "requests.post(u, timeout=5, verify=False, allow_redirects=False)",
                "verify desligado",
            ),
            (
                "requests.post(u, timeout=5, verify=caminho, allow_redirects=False)",
                "verify desligado",
            ),
            ("sessao.get(u, verify=False)", "verify desligado"),
            ("sessao.verify = False", "verify desligado"),
            (
                "httpx.get(u, timeout=5, follow_redirects=True)",
                "redirecionamento seguido",
            ),
            ("requests.post(u, timeout=5)", "redirecionamento seguido"),
            (
                "requests.get(u, timeout=5, allow_redirects=True)",
                "redirecionamento seguido",
            ),
            (
                "requests.get(u, timeout=5, allow_redirects=seguir)",
                "redirecionamento seguido",
            ),
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra, "api_client.py")
        self.nao_acusa("requests.post(u, timeout=5, allow_redirects=False)\n")
        self.acusa("sessao.post(u, timeout=5)", "redirecionamento seguido", "x.py")
        self.acusa("sessao.post(u, allow_redirects=False)", "sem timeout", "x.py")
        self.nao_acusa("sessao.post(u, timeout=5, allow_redirects=False)\n")
        self.nao_acusa(
            "requests.post(u, timeout=5, verify=True, allow_redirects=False)\n"
        )
        self.nao_acusa("dados.get('chave')\n")

    def test_r_jinja_sem_autoescape_ou_com_markup(self):
        for fonte, regra in (
            ("Environment(autoescape=False)", "autoescape desligado"),
            ("Environment(loader=c, autoescape=modo)", "autoescape desligado"),
            ("app.jinja_env.autoescape = False", "autoescape desligado"),
            ("app.jinja_options = {'autoescape': False}", "autoescape desligado"),
            ("html = Markup(texto)", "Markup em código"),
            ("html = markupsafe.Markup(texto)", "Markup em código"),
            ("render_template_string(modelo, nome=nome)", "render_template_string"),
            (
                "flask.render_template_string('<p>{{ x }}</p>')",
                "render_template_string",
            ),
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, regra, "web/painel.py")
        for fonte in (
            "Environment(autoescape=True)\n",
            "Environment(autoescape=select_autoescape(['html']))\n",
            "app.jinja_env.autoescape = True\n",
            "render_template('lista.html', execucoes=execucoes)\n",
        ):
            with self.subTest(fonte=fonte):
                self.nao_acusa(fonte, "web/painel.py")

    def test_r2_template_com_safe_ou_sem_autoescape(self):
        for texto, regra in (
            ("<td>{{ r.motivo|safe }}</td>", "|safe"),
            ("<td>{{ r.motivo | safe }}</td>", "|safe"),
            ("{% filter safe %}{{ x }}{% endfilter %}", "|safe"),
            ("{% autoescape false %}{{ x }}{% endautoescape %}", "autoescape"),
            ("{%- autoescape False -%}{{ x }}{% endautoescape %}", "autoescape"),
        ):
            with self.subTest(texto=texto):
                achados = violacoes_template("lista.html", texto)
                self.assertTrue(any(regra in a for a in achados), achados)
        self.assertEqual(
            violacoes_template("lista.html", "<td>{{ r.motivo }}</td>\n"), []
        )
        self.assertEqual(
            violacoes_template("lista.html", "<td>{{ r.safety }}</td>\n"), []
        )

    def test_s_interface_sem_inline_script_nem_url_externa(self):
        for caminho, texto, regra in (
            ("base.html", '<p style="color:red">x</p>', "style inline"),
            ("base.html", "<p STYLE = 'x'>x</p>", "style inline"),
            ("base.html", "<style>p{}</style>", "<style>"),
            ("base.html", "<script>alert(1)</script>", "<script>"),
            ("base.html", '<script src="/s.js"></script>', "<script>"),
            ("base.html", '<img src="/a.svg" onerror="x()">', "atributo on*"),
            ("base.html", '<body onload="x()">', "atributo on*"),
            ("base.html", '<link href="https://cdn.exemplo/x.css">', "URL externa"),
            ("base.html", '<link href="//cdn.exemplo/x.css">', "URL externa"),
            ("base.html", '<a href="javascript:x()">', "javascript:"),
            ("icone.svg", "<svg><script>x()</script></svg>", "<script>"),
            ("icone.svg", '<svg onload="x()"></svg>', "atributo on*"),
            ("painel.css", "@import url(http://cdn.exemplo/f.css);", "URL externa"),
            ("painel.css", "src: url('//cdn.exemplo/f.woff2');", "URL externa"),
            ("painel.css", 'src: url("https://x/f.woff2");', "URL externa"),
            ("painel.css", "@import url(local.css);", "@import"),
        ):
            with self.subTest(caminho=caminho, texto=texto):
                achados = violacoes_interface(caminho, texto)
                self.assertTrue(any(regra in a for a in achados), achados)
        for caminho, texto in (
            ("base.html", '<link rel="stylesheet" href="/painel/static/css/p.css">'),
            ("base.html", "<a href=\"{{ url_for('painel.lista') }}\">Lista</a>"),
            ("base.html", "<p>Execuções concluídas</p>"),
            ("icone.svg", '<svg xmlns="http://www.w3.org/2000/svg"><path/></svg>'),
            ("painel.css", "src: url('../fonts/plex.woff2') format('woff2');"),
            ("painel.css", ":root { color-scheme: light dark; }"),
        ):
            with self.subTest(caminho=caminho, texto=texto):
                self.assertEqual(violacoes_interface(caminho, texto), [])

    def test_s_script_aceito_so_como_arquivo_proprio_e_vazio(self):
        local = "{{ url_for('painel.static', filename='js/tema.js') }}"
        for texto in (
            f'<script src="{local}"></script>',
            '<script src="/painel/static/js/tema.js"></script>',
        ):
            self.assertEqual(violacoes_interface("base.html", texto), [])
        for texto in (
            f'<script src="{local}">alert(1)</script>',
            f'<script src="{local}" onload="x()"></script>',
            '<script src="https://cdn.exemplo/x.js"></script>',
            '<script src="//cdn.exemplo/x.js"></script>',
            '<script src="{{ dado }}"></script>',
            '<script src="/painel/static/js/../../x.js"></script>',
            "<script type='module'>x()</script>",
        ):
            with self.subTest(texto=texto):
                self.assertTrue(violacoes_interface("base.html", texto))
        svg = '<script src="/painel/static/js/tema.js"></script>'
        self.assertTrue(violacoes_interface("icone.svg", svg))

    def test_s_js_com_api_proibida_e_acusado(self):
        for texto in (
            "p.innerHTML = dado;",
            'p["innerHTML"] = dado;',
            "p.outerHTML = dado;",
            "p.insertAdjacentHTML('beforeend', dado);",
            "p.setHTMLUnsafe(dado);",
            "new DOMParser().parseFromString(dado, 'text/html');",
            "eval(dado);",
            "window.eval (dado);",
            "new Function(dado)();",
            "new Function (dado)();",
            "document.write(dado);",
            "document\n  .writeln(dado);",
            "setTimeout('x()', 10);",
            "setTimeout(`x()`, 10);",
            "setInterval(\n  dado, 10);",
            "const depois = setTimeout;",
            "p.style.color = 'red';",
            "p.setAttribute('style', dado);",
            "fetch('https://exemplo/x');",
            "import('/x.js');",
        ):
            with self.subTest(texto=texto):
                self.assertTrue(violacoes_js("x.js", texto))
        for texto in (
            "p.textContent = dado;",
            "setTimeout(() => { p.textContent = dado; }, 10);",
            "setInterval(function () { f(); }, 10);",
            "p.addEventListener('click', function () { f(); });",
            "raiz.setAttribute('data-tema', tema);",
        ):
            with self.subTest(texto=texto):
                self.assertEqual(violacoes_js("x.js", texto), [])

    def test_s_varredura_de_js_cobre_a_pasta_e_acusa_script_fora_dela(self):
        with tempfile.TemporaryDirectory() as pasta:
            web = Path(pasta) / "web"
            (web / "static" / "js").mkdir(parents=True)
            (web / "static" / "js" / "a.js").write_text("x();\neval(y);\n")
            (web / "static" / "js" / "b.txt").write_text("x")
            (web / "solto.js").write_text("x();\n")
            achados = violacoes_do_js(Path(pasta))
        self.assertEqual(len(achados), 3, achados)
        self.assertIn("web/static/js/a.js:2: eval", achados)

    def test_s2_varredura_inclui_svg_e_css(self):
        with tempfile.TemporaryDirectory() as pasta:
            static = Path(pasta) / "web" / "static"
            (static / "css").mkdir(parents=True)
            (static / "css" / "p.css").write_text("a{}\n@import url(x.css);\n")
            (static / "i.svg").write_text("<svg onload='x()'/>\n")
            achados = violacoes_da_interface(Path(pasta))
        self.assertEqual(
            achados,
            [
                "web/static/css/p.css:2: @import",
                "web/static/i.svg:1: atributo on*",
            ],
        )

    def test_k_assert_e_random(self):
        self.acusa("assert x > 0", "assert no pacote")
        self.acusa("def f(x):\n    assert x, 'msg'", "assert no pacote")
        for fonte in (
            "import random",
            "from random import choice",
            "import random as r",
            "from random import SystemRandom",
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "random fora do gerador")
        self.nao_acusa("import random", arquivo=UNICO_COM_RANDOM)
        self.nao_acusa("import secrets\nsecrets.token_hex(8)")


METODOS_DE_LEITURA = frozenset({"GET", "HEAD", "OPTIONS"})


def rotas_do_painel(app) -> dict[str, set[str]]:
    """Caminho de cada rota sob /painel -> métodos aceitos."""
    rotas: dict[str, set[str]] = {}
    for regra in app.url_map.iter_rules():
        if regra.rule == "/painel" or regra.rule.startswith("/painel/"):
            rotas.setdefault(regra.rule, set()).update(regra.methods)
    return rotas


def rotas_que_gravam(app) -> list[str]:
    return [
        f"{caminho}: {metodo}"
        for caminho, metodos in sorted(rotas_do_painel(app).items())
        for metodo in sorted(metodos - METODOS_DE_LEITURA)
    ]


class TestePainelSoLe(unittest.TestCase):
    def test_escrita_no_banco_e_acusada(self):
        for fonte in (
            "db.conectar(banco)",
            "db.gravar_relatorio(c, r, h)",
            "db.preparar_banco(banco)",
            "db.SQL_INSERIR_RUN",
            "f = db.gravar_relatorio",
            "getattr(db, 'conectar')(banco)",
            "from ops_report.web.db import conectar",
            "from ops_report.web import db as banco",
            "import ops_report.web.db",
            "sqlite3.connect('x')",
            "from sqlite3 import connect",
            "conexao().execute('DELETE FROM runs')",
            "conexao().executescript('x')",
        ):
            with self.subTest(fonte=fonte):
                achados = violacoes_so_leitura("x.py", fonte)
                self.assertTrue(achados)
                self.assertIn("painel só lê", achados[0])
        self.assertEqual(
            violacoes_so_leitura("x.py", "db.listar_execucoes(conexao(), 1, 0)"), []
        )


class TesteSoDuasRotasGravam(unittest.TestCase):
    def test_allowlist_das_rotas_que_gravam(self):
        achados = set()
        for caminho in sorted((PACOTE / "web").glob("*.py")):
            achados |= rotas_ast_que_gravam(
                f"web/{caminho.name}", caminho.read_text("utf-8")
            )
        self.assertEqual(achados, ROTAS_QUE_GRAVAM)

    def test_mapa_de_rotas_do_app_so_tem_essas_duas(self):
        from tests.test_web_painel import BasePainel

        base = BasePainel()
        base.setUp()
        self.addCleanup(base.doCleanups)
        gravam = {
            (regra.rule, metodo)
            for regra in base.app.url_map.iter_rules()
            for metodo in regra.methods - METODOS_DE_LEITURA
        }
        self.assertEqual(gravam, {("/v1/reports", "POST"), ("/painel/enviar", "POST")})

    def test_rota_nova_que_grave_e_acusada(self):
        for fonte, esperado in (
            ("@p.post('/x')\ndef a(): pass", "POST /x"),
            ("@p.delete('/x')\ndef a(): pass", "DELETE /x"),
            ("@p.route('/x', methods=['GET', 'put'])\ndef a(): pass", "PUT /x"),
            ("@p.route('/x', methods=M)\ndef a(): pass", "? /x"),
            ("@p.get('/x')\ndef a(): db.gravar_envio(c)", "GET /x"),
            ("@p.route('/x')\ndef a(): db.conectar(b)", "GET /x"),
            ("@p.get('/x')\ndef a(): c.execute('DELETE FROM runs')", "GET /x"),
            ("@p.get('/x')\ndef a(): sqlite3.connect('x')", "GET /x"),
            ("@p.get('/x')\ndef a(): b()\ndef b(): db.migrar(c)", "GET /x"),
            ("@p.get('/x')\ndef a(): getattr(db, 'migrar')(c)", "GET /x"),
            ("@p.get('/x')\ndef a():\n    outro = db\n    outro.migrar(c)", "GET /x"),
            (
                "from ops_report.web.db import migrar as m\n"
                "@p.get('/x')\ndef a(): m(c)",
                "GET /x",
            ),
            ("@p.before_request\ndef a(): db.migrar(c)", "before_request a"),
            ("p.add_url_rule('/x', view_func=a)", "add_url_rule"),
            ("from ops_report.web import db as banco", "db com outro nome"),
            ("import ops_report.web.db as banco", "db com outro nome"),
        ):
            with self.subTest(fonte=fonte):
                self.assertEqual(
                    rotas_ast_que_gravam("x.py", fonte), {f"x.py: {esperado}"}
                )
        leitura = "@p.get('/x')\ndef a(): b()\ndef b(): db.listar_execucoes(c, 1, 0)"
        self.assertEqual(rotas_ast_que_gravam("x.py", leitura), set())


class TestePainelSoComMetodosDeLeitura(unittest.TestCase):
    """Só o envio de CSV aceita POST, e ele tem proteção própria contra CSRF."""

    def test_rotas_do_painel_so_aceitam_leitura_menos_o_envio(self):
        from tests.test_web_painel import BasePainel

        base = BasePainel()
        base.setUp()
        self.addCleanup(base.doCleanups)
        self.assertEqual(
            set(rotas_do_painel(base.app)),
            {
                "/painel/",
                "/painel/sair",
                "/painel/enviar",
                "/painel/execucoes/<run_id>",
                "/painel/execucoes/<run_id>/pdf",
                "/painel/static/<path:filename>",
            },
        )
        self.assertEqual(rotas_que_gravam(base.app), ["/painel/enviar: POST"])

    def test_rota_que_grava_e_acusada(self):
        from flask import Flask

        app = Flask("falso")
        app.add_url_rule("/painel/x", "x", lambda: "", methods=["GET", "POST"])
        app.add_url_rule("/painel/y", "y", lambda: "", methods=["DELETE"])
        app.add_url_rule("/v1/z", "z", lambda: "", methods=["POST"])
        self.assertEqual(
            rotas_que_gravam(app), ["/painel/x: POST", "/painel/y: DELETE"]
        )


# CSP do painel escrita por extenso: mudar a política exige mudar este teste.
CSP_PAINEL_FIXA = (
    "default-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
    "script-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
HOSTIS = (
    "<script>alert(1)</script>",
    '<img src=x style="color:red" onerror="alert(1)">',
    "javascript:alert(1)",
)
TAG_HTML = re.compile(r"<[^>]*>")


class TestePainelRenderizado(unittest.TestCase):
    """As regras de interface valem também para o HTML que sai, com dado hostil.

    Texto escapado não tem "<", então só as tags (onde ficam os atributos)
    são conferidas: um "style=" escapado dentro do texto é inofensivo. Os
    <script src> de static/js saem antes; qualquer outro é acusado.
    """

    def setUp(self):
        from tests.test_web_db import relatorio
        from tests.test_web_painel import BasePainel, CERTA

        self.base = BasePainel()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.certa = CERTA
        self.run = "20261218T100000Z-0123abcd"
        self.base.gravar(
            relatorio(
                self.run,
                avisos=list(HOSTIS),
                rejeicoes=[
                    {"linha": n, "campo": "placa", "valor": h, "motivo": h}
                    for n, h in enumerate(HOSTIS, 2)
                ],
            ),
            relatorio("20261218T100001Z-0123abcd", status="falha"),
        )

    def paginas(self):
        from ops_report.web.painel import codigo_do_grupo

        detalhe = f"/painel/execucoes/{self.run}"
        return (
            "/painel/",
            "/painel/?status=falha",
            "/painel/?status=%3Cscript%3E",
            detalhe,
            f"{detalhe}?pagina=1",
            f"{detalhe}?grupo={codigo_do_grupo('placa', HOSTIS[0])}",
            f"{detalhe}?grupo=%3Cscript%3E",
            f"{detalhe}?campo=%3Cscript%3E&motivo=%3Cscript%3E",
            "/painel/nada",
        )

    def test_html_renderizado_sem_script_inline_ou_externo_estilo_nem_on(self):
        for caminho in self.paginas():
            with self.subTest(caminho=caminho):
                resposta = self.base.cliente.get(caminho, headers=self.certa)
                html = SCRIPT_LOCAL.sub("", resposta.get_data(as_text=True))
                self.assertNotIn("<script", html.lower())
                tags = "\n".join(TAG_HTML.findall(html))
                achados = [
                    regra
                    for padrao, regra in REGRAS_DE_INTERFACE
                    if padrao.search(tags)
                ]
                self.assertEqual(achados, [])

    def test_csp_do_painel_identica_em_toda_pagina(self):
        for caminho in self.paginas():
            with self.subTest(caminho=caminho):
                resposta = self.base.cliente.get(caminho, headers=self.certa)
                self.assertEqual(
                    resposta.headers["Content-Security-Policy"], CSP_PAINEL_FIXA
                )


if __name__ == "__main__":
    unittest.main()

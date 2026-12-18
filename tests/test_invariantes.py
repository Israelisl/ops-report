import ast
import subprocess  # nosec B404
import tempfile
import unicodedata
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PACOTE = RAIZ / "ops_report"
UNICO_COM_ARQUIVO = "arquivos.py"

# (arquivo, chamada) -> justificativa. Fica vazio sempre que der.
EXCECOES_ARQUIVO = {
    ("images.py", "Image.open"): (
        "recebe um io.BytesIO com os bytes lidos por "
        "arquivos.ler_arquivo_comum, nunca um caminho"
    ),
}

CHAMADAS_DE_ARQUIVO = {"open", "os.open", "os.fdopen"}
METODOS_DE_ARQUIVO = {"open", "read_text", "read_bytes", "write_text", "write_bytes"}
MODULOS_DE_ARQUIVO = {"tempfile", "shutil"}
PROIBIDAS = {"os.system", "eval", "exec", "yaml.load"}
CATEGORIAS_PROIBIDAS = {"Cc", "Cf", "Zl", "Zp", "Co", "Cn"}
CONTROLES_PERMITIDOS = {"\n", "\r", "\t"}


def _nome(no: ast.AST) -> str:
    if isinstance(no, ast.Name):
        return no.id
    if isinstance(no, ast.Attribute):
        return f"{_nome(no.value)}.{no.attr}"
    return "?"


def _palavra_chave(chamada: ast.Call, nome: str) -> ast.keyword | None:
    return next((k for k in chamada.keywords if k.arg == nome), None)


def violacoes_codigo(arquivo: str, fonte: str) -> list[str]:
    """Lista "arquivo:linha: regra (chamada)" de cada violação no código-fonte."""
    achados = []

    def acusar(no: ast.AST, regra: str, chamada: str) -> None:
        achados.append(f"{arquivo}:{no.lineno}: {regra} ({chamada})")

    for no in ast.walk(ast.parse(fonte)):
        if isinstance(no, (ast.Import, ast.ImportFrom)):
            modulos = [a.name for a in no.names] + [getattr(no, "module", "") or ""]
            if any(m.split(".")[0] == "pickle" for m in modulos):
                acusar(no, "pickle", "import")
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
        shell = _palavra_chave(no, "shell")
        if shell is not None and not (
            isinstance(shell.value, ast.Constant) and shell.value.value is False
        ):
            acusar(no, "shell=True", nome)
        if nome in PROIBIDAS or nome.split(".")[0] == "pickle":
            acusar(no, "chamada proibida", nome)
        if nome.endswith("smtplib.SMTP") or nome in ("SMTP", "SMTP_SSL"):
            if _palavra_chave(no, "local_hostname") is None:
                acusar(no, "SMTP sem local_hostname", nome)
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


class TesteInvariantesDoCodigo(unittest.TestCase):
    def test_codigo_do_pacote_respeita_as_regras(self):
        achados = []
        for caminho in sorted(PACOTE.glob("*.py")):
            achados += violacoes_codigo(caminho.name, caminho.read_text("utf-8"))
        self.assertEqual(achados, [], "\n" + "\n".join(achados))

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


class TesteRegrasFalhamQuandoVioladas(unittest.TestCase):
    """Cada regra acusa um exemplo gravado num arquivo temporário."""

    def acusa(self, fonte: str, regra: str, arquivo: str = "exemplo.py") -> None:
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / arquivo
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
        ):
            with self.subTest(fonte=fonte):
                self.acusa(fonte, "arquivo fora de arquivos.py")
        self.nao_acusa("open('x')", arquivo=UNICO_COM_ARQUIVO)

    def test_b_mkdir_sem_mode(self):
        self.acusa("Path('x').mkdir(parents=True)", "mkdir sem mode")
        self.nao_acusa("Path('x').mkdir(mode=0o750, parents=True)")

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
        self.nao_acusa("subprocess.run(['ls'], shell=False)")

    def test_d_smtp_sem_local_hostname(self):
        self.acusa("smtplib.SMTP('h', 25)", "SMTP sem local_hostname")
        self.nao_acusa("smtplib.SMTP('h', 25, local_hostname='exemplo.com')")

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


if __name__ == "__main__":
    unittest.main()

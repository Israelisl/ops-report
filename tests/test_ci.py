import re
import unittest
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parent.parent
TRAVADOS = ("requirements.txt", "requirements-dev.txt")
PACOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!]+")
HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}")


def violacoes_requirements(texto: str) -> list[str]:
    """Cada dependência com versão exata e ao menos um sha256, e nada além disso.

    Opção solta (--index-url, -r, -e) ou endereço no lugar do nome mudaria a
    origem do pacote e é acusado.
    """
    achados = []
    linhas = [linha.split(" #")[0].strip() for linha in texto.splitlines()]
    uteis = "\n".join(linha for linha in linhas if not linha.startswith("#"))
    for item in uteis.replace("\\\n", " ").splitlines():
        partes = item.split()
        if not partes:
            continue
        nome, *hashes = partes
        if not PACOTE.fullmatch(nome):
            achados.append(f"{nome}: sem versão exata")
        elif not hashes or not all(HASH.fullmatch(h) for h in hashes):
            achados.append(f"{nome}: sem hash sha256")
    return achados


def versoes(texto: str) -> dict[str, str]:
    """Nome normalizado e versão de cada dependência travada."""
    pares = (
        linha.split()[0].split("==")
        for linha in texto.splitlines()
        if PACOTE.match(linha)
    )
    return {re.sub(r"[-_.]+", "-", nome).lower(): versao for nome, versao in pares}


class TesteRequirements(unittest.TestCase):
    BOM = "flask==3.1.3 \\\n    --hash=sha256:" + "a" * 64 + "\n    # via algo\n"

    def test_toda_dependencia_tem_versao_exata_e_hash(self):
        for nome in TRAVADOS:
            with self.subTest(arquivo=nome):
                texto = (RAIZ / nome).read_text("utf-8")
                self.assertTrue(versoes(texto))
                self.assertEqual(violacoes_requirements(texto), [])

    def test_dependencia_comum_tem_a_mesma_versao_nos_dois(self):
        producao, dev = (versoes((RAIZ / n).read_text("utf-8")) for n in TRAVADOS)
        for nome in producao.keys() & dev.keys():
            self.assertEqual(producao[nome], dev[nome], nome)

    def test_regra_falha_quando_violada(self):
        self.assertEqual(violacoes_requirements(self.BOM), [])
        for ruim in (
            "flask==3.1.3\n",
            "flask>=3 --hash=sha256:" + "a" * 64 + "\n",
            "flask==3.1.3 --hash=md5:" + "a" * 32 + "\n",
            "--index-url https://exemplo.test/simple\n",
            "flask @ https://exemplo.test/flask.whl\n",
        ):
            with self.subTest(ruim=ruim):
                self.assertTrue(violacoes_requirements(self.BOM + ruim))


ACAO = re.compile(r"[A-Za-z0-9._/-]+@[0-9a-f]{40}")
SEGREDO = re.compile(r"secrets\.(\w+)")
# A regra da main exige estes nomes: mudar um deles trava todo merge.
JOBS = {"testes", "seguranca", "segredos", "ansible"}


def violacoes_workflow(texto: str) -> list[str]:
    """Controles do CI: token só de leitura, ações fixas e instalação com hash."""
    fluxo = yaml.safe_load(texto)
    achados = []
    # O YAML 1.1 lê a chave "on" como True.
    if set(fluxo[True]) != {"push", "pull_request"}:
        achados.append("gatilho fora de push e pull_request")
    if fluxo.get("permissions") != {"contents": "read"}:
        achados.append("permissions no topo diferente de contents: read")
    if fluxo.get("concurrency", {}).get("cancel-in-progress") is not True:
        achados.append("sem cancelamento de execução repetida")
    if set(SEGREDO.findall(texto)) - {"GITHUB_TOKEN"}:
        achados.append("segredo do repositório no CI")
    for nome, job in fluxo["jobs"].items():
        if "permissions" in job:
            achados.append(f"{nome}: permissions próprio")
        if not 0 < job.get("timeout-minutes", 0) <= 15:
            achados.append(f"{nome}: sem timeout-minutes")
        if str(job["runs-on"]).endswith("-latest"):
            achados.append(f"{nome}: runner sem versão fixa")
        for passo in job["steps"]:
            achados += [f"{nome}: {achado}" for achado in _violacoes_passo(passo)]
    return achados


def _violacoes_passo(passo: dict) -> list[str]:
    achados = []
    usa, comando = passo.get("uses"), passo.get("run", "")
    if usa and not ACAO.fullmatch(usa):
        achados.append("ação sem SHA de commit")
    if usa and usa.startswith("actions/checkout@"):
        if passo.get("with", {}).get("persist-credentials") is not False:
            achados.append("checkout guarda a credencial")
    if "${{" in comando:
        achados.append("expressão dentro de run")
    if "pip install" in comando and "--require-hashes" not in comando:
        achados.append("pip install sem --require-hashes")
    if passo.get("continue-on-error") or "|| true" in comando:
        achados.append("falha ignorada")
    return achados


class TesteWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texto = (RAIZ / ".github/workflows/ci.yml").read_text("utf-8")
        cls.jobs = yaml.safe_load(cls.texto)["jobs"]

    def comandos(self, job: str) -> str:
        return "\n".join(passo.get("run", "") for passo in self.jobs[job]["steps"])

    def test_workflow_respeita_os_controles(self):
        self.assertEqual(violacoes_workflow(self.texto), [])

    def test_jobs_tem_os_nomes_exigidos_pela_regra_da_main(self):
        self.assertEqual(set(self.jobs), JOBS)

    def test_cada_verificacao_roda_no_seu_job(self):
        for job, comando in (
            ("testes", "python -m unittest discover -s tests"),
            ("testes", "ruff format --check ."),
            ("seguranca", "bandit -r ops_report -ll"),
            ("seguranca", "pip-audit -r requirements.txt --strict"),
            ("seguranca", "pip-audit -r requirements-dev.txt --strict"),
            # Sem isso, o ansible do pipx do runner vem antes do instalado pelo apt.
            ("ansible", "PATH=/usr/bin:/bin ansible-lint --offline ansible/"),
        ):
            with self.subTest(job=job, comando=comando):
                self.assertIn(comando, self.comandos(job))

    def test_gitleaks_ve_o_historico_inteiro(self):
        checkout, gitleaks = self.jobs["segredos"]["steps"]
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        self.assertTrue(gitleaks["uses"].startswith("gitleaks/gitleaks-action@"))

    def test_regras_falham_quando_violadas(self):
        for certo, errado, regra in (
            ("  pull_request:", "  pull_request_target:", "gatilho"),
            ("contents: read", "contents: write", "permissions no topo"),
            ("cancel-in-progress: true", "cancel-in-progress: false", "cancelamento"),
            ("secrets.GITHUB_TOKEN", "secrets.OUTRO", "segredo"),
            ("timeout-minutes: 15", "env: {}", "timeout"),
            ("ubuntu-26.04", "ubuntu-latest", "runner"),
            ("persist-credentials: false", "persist-credentials: true", "credencial"),
            ("--require-hashes", "", "pip install"),
            ("run: ruff", "run: echo ${{ github.head_ref }} ruff", "expressão"),
            ("--check .", "--check . || true", "ignorada"),
        ):
            with self.subTest(regra=regra):
                self.assertIn(certo, self.texto)
                achados = violacoes_workflow(self.texto.replace(certo, errado))
                self.assertTrue(any(regra in a for a in achados), achados)
        solta = re.sub(r"@[0-9a-f]{40}", "@v7", self.texto)
        self.assertTrue(any("SHA" in a for a in violacoes_workflow(solta)))


if __name__ == "__main__":
    unittest.main()

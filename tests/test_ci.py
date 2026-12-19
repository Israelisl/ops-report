import re
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()

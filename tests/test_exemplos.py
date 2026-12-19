import unittest
from datetime import date
from pathlib import Path

from ops_report.models import ARQUIVO_CSV, STATUS_PERMITIDOS
from ops_report.validation import validar_csv

EXEMPLOS = Path(__file__).resolve().parent.parent / "exemplos"
HOJE = date(2026, 12, 18)
MAX_LINHAS = 200
# Faixa, e não contagem exata: os exemplos podem ser refeitos sem mudar o teste.
REJEITADAS = {
    "entregas-semana.csv": (0.01, 0.15),
    "entregas-com-problemas.csv": (0.20, 0.50),
}


class TesteExemplos(unittest.TestCase):
    def test_todo_exemplo_tem_faixa_e_nome_aceito_como_rotulo(self):
        nomes = {caminho.name for caminho in EXEMPLOS.iterdir()}
        self.assertEqual(nomes, set(REJEITADAS))
        for nome in nomes:
            self.assertTrue(ARQUIVO_CSV.fullmatch(nome))

    def test_exemplos_passam_pela_validacao_dentro_da_faixa(self):
        for nome, (minimo, maximo) in REJEITADAS.items():
            with self.subTest(nome=nome):
                # validar_csv recusa o arquivo se o cabeçalho sair do contrato.
                with self.assertLogs("ops_report.validation", "WARNING"):
                    resultado = validar_csv(EXEMPLOS / nome, hoje=HOJE)
                total = len(resultado.validas) + resultado.linhas_rejeitadas
                self.assertEqual(resultado.falhas, [])
                self.assertTrue(30 <= total <= MAX_LINHAS, total)
                proporcao = resultado.linhas_rejeitadas / total
                self.assertTrue(minimo <= proporcao <= maximo, proporcao)
                self.assertGreaterEqual(len({e.data for e in resultado.validas}), 3)
                self.assertEqual(
                    {e.status for e in resultado.validas}, set(STATUS_PERMITIDOS)
                )

    def test_exemplos_sao_texto_sem_payload(self):
        for nome in REJEITADAS:
            texto = (EXEMPLOS / nome).read_text("utf-8")
            for trecho in ("<", "DROP", "..", "Ignore", "=", "@"):
                with self.subTest(nome=nome, trecho=trecho):
                    self.assertNotIn(trecho, texto)


if __name__ == "__main__":
    unittest.main()

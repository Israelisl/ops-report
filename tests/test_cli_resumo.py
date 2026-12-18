import json
import stat
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from ops_report import cli, models
from ops_report.arquivos import ArquivoRecusado
from tests.apoio import umask

RUN = "20261218T060000Z-ab12cd34"


def resumo() -> models.ResumoExecucao:
    return models.ResumoExecucao(
        run_id=RUN,
        inicio=datetime(2026, 12, 18, 6, tzinfo=UTC),
        fim=datetime(2026, 12, 18, 6, 0, 3, tzinfo=UTC),
        contagens=models.Contagens(entregas=2, validas=2),
        status=models.STATUS_CONCLUIDO,
    )


class TesteGravarResumo(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)

    def test_grava_o_json_do_resumo_em_0600(self):
        with umask(0):
            caminho = cli.gravar_resumo(resumo(), self.raiz)
        self.assertEqual(caminho, self.raiz / f"resumo-{RUN}.json")
        self.assertEqual(json.loads(caminho.read_text()), resumo().para_dict())
        self.assertEqual(stat.S_IMODE(caminho.stat().st_mode), 0o600)

    def test_falha_no_meio_da_escrita_nao_deixa_arquivo_final_nem_temporario(self):
        parcial = {"run_id": RUN, "contagens": {"entregas": 1}, "quebra": object()}
        with (
            mock.patch.object(models.ResumoExecucao, "para_dict", return_value=parcial),
            self.assertRaises(TypeError),
        ):
            cli.gravar_resumo(resumo(), self.raiz)
        self.assertEqual(list(self.raiz.iterdir()), [])

    def test_pasta_com_link_e_recusada_sem_gravar_no_alvo(self):
        alvo = self.raiz / "alvo"
        alvo.mkdir()
        (self.raiz / "saida").symlink_to(alvo)
        with self.assertRaises(ArquivoRecusado):
            cli.gravar_resumo(resumo(), self.raiz / "saida")
        self.assertEqual(list(alvo.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

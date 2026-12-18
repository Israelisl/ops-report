import dataclasses
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from ops_report import models
from ops_report.models import Rejeicao


class TesteRejeicao(unittest.TestCase):
    def test_guarda_linha_campo_valor_e_motivo(self):
        rejeicao = Rejeicao(linha=3, campo="placa", valor="ABC12", motivo="formato")
        self.assertEqual(
            dataclasses.astuple(rejeicao), (3, "placa", "ABC12", "formato")
        )

    def test_e_imutavel(self):
        rejeicao = Rejeicao(linha=3, campo="placa", valor="ABC12", motivo="formato")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            rejeicao.valor = "outro"


class TesteRunId(unittest.TestCase):
    def test_padrao_aceita_o_formato_fixo(self):
        self.assertTrue(models.RUN_ID.fullmatch("20261217T060000Z-ab12cd34"))

    def test_padrao_recusa_qualquer_desvio(self):
        for run_id in (
            "",
            "20261217T060000Z-ab12",
            "20261217T060000Z-AB12CD34",
            "20261217T060000-ab12cd34",
            "20261217T060000Z-ab12cd34\n",
            "../20261217T060000Z-ab12cd34",
            "20261217T060000Z-ab12cd3/",
            "2026121T060000Z-ab12cd34",
        ):
            with self.subTest(run_id=run_id):
                self.assertIsNone(models.RUN_ID.fullmatch(run_id))

    def test_novo_run_id_passa_no_padrao(self):
        self.assertTrue(models.RUN_ID.fullmatch(models.novo_run_id()))

    def test_novo_run_id_usa_o_horario_utc(self):
        antes = datetime.now(UTC).replace(microsecond=0)
        run_id = models.novo_run_id()
        depois = datetime.now(UTC)
        horario = datetime.strptime(run_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        self.assertTrue(antes <= horario <= depois + timedelta(seconds=1))

    def test_sufixo_vem_de_secrets_token_hex(self):
        with mock.patch.object(
            models.secrets, "token_hex", return_value="0f0f0f0f"
        ) as gerar:
            self.assertTrue(models.novo_run_id().endswith("-0f0f0f0f"))
        gerar.assert_called_once_with(4)

    def test_dois_run_ids_seguidos_sao_diferentes(self):
        self.assertNotEqual(models.novo_run_id(), models.novo_run_id())


if __name__ == "__main__":
    unittest.main()

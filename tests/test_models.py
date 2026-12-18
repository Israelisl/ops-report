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


INVISIVEIS = {
    "\u202e": "\\u202e",
    "\u200b": "\\u200b",
    "\u2028": "\\u2028",
    "\ufeff": "\\ufeff",
    "\x1b": "\\u001b",
    "\U000e0001": "\\U000e0001",
}


class TesteTextoVisivel(unittest.TestCase):
    def test_caractere_nao_imprimivel_vira_escape_visivel(self):
        for cru, visivel in INVISIVEIS.items():
            with self.subTest(cru=repr(cru)):
                self.assertEqual(models.texto_visivel(f"a{cru}b"), f"a{visivel}b")

    def test_texto_imprimivel_com_acento_fica_igual(self):
        for texto in ("São João", "D'Ávila", "<b>x</b>", "a b", ""):
            with self.subTest(texto=texto):
                self.assertEqual(models.texto_visivel(texto), texto)


class TesteRejeicaoNeutralizada(unittest.TestCase):
    def test_valor_guardado_nao_tem_caractere_cru(self):
        cru = "".join(INVISIVEIS)
        rejeicao = Rejeicao(1, "origem", f"Santos{cru}fim", "caractere de controle")
        self.assertEqual(
            rejeicao.valor, "Santos" + "".join(INVISIVEIS.values()) + "fim"
        )
        self.assertTrue(rejeicao.valor.isprintable())

    def test_valor_neutralizado_continua_com_teto(self):
        rejeicao = Rejeicao(1, "origem", "\u202e" * 200, "caractere de controle")
        self.assertEqual(len(rejeicao.valor), models.TAMANHO_VALOR_REJEICAO)
        self.assertTrue(rejeicao.valor.isprintable())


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

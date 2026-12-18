import dataclasses
import unittest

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


if __name__ == "__main__":
    unittest.main()

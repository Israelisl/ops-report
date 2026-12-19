import copy
import unittest

from ops_report.web.relatorio import (
    MAX_AVISOS,
    MAX_REJEICOES,
    RelatorioInvalido,
    validar_relatorio,
)
from tests.test_web_db import relatorio

HEALTH = {
    "estado": "alerta",
    "cpu": 91.5,
    "memoria": 40,
    "disco_livre": 70.0,
    "alertas": ["cpu"],
    "falha": None,
    "alerta_nao_enviado": False,
}


class TestValidarRelatorio(unittest.TestCase):
    def recusa(self, dados) -> str:
        with self.assertRaises(RelatorioInvalido) as erro:
            validar_relatorio(dados)
        return erro.exception.motivo

    def test_relatorio_valido_volta_igual(self):
        for health in (None, HEALTH):
            with self.subTest(health=health):
                dados = relatorio(health=health)
                self.assertEqual(validar_relatorio(copy.deepcopy(dados)), dados)

    def test_corpo_que_nao_e_objeto_e_recusado(self):
        for dados in (None, [], "texto", 1):
            with self.subTest(dados=dados):
                self.recusa(dados)

    def test_campo_desconhecido_ou_faltando_e_recusado(self):
        self.recusa(relatorio(extra=1))
        dados = relatorio()
        del dados["avisos"]
        self.recusa(dados)
        dados = relatorio()
        dados["contagens"]["outra"] = 1
        self.recusa(dados)
        dados = relatorio()
        dados["rejeicoes"][0]["sql"] = "x"
        self.recusa(dados)

    def test_nome_de_arquivo_fora_do_padrao_e_recusado_e_sem_ele_e_aceito(self):
        for arquivo in (
            "../entregas.csv",
            "/tmp/entregas.csv",
            "entregas.exe",
            "a b.csv",
            "a\u202e.csv",
            "<b>.csv",
            "entregas.csv\n",
            "x" * 61 + ".csv",
            "",
            7,
        ):
            with self.subTest(arquivo=arquivo):
                self.assertEqual(
                    self.recusa(relatorio(arquivo=arquivo)), "arquivo inválido"
                )
        dados = relatorio()
        del dados["arquivo"]
        self.assertIsNone(validar_relatorio(dados)["arquivo"])

    def test_run_id_fora_do_padrao_e_recusado(self):
        for run_id in (
            "../../etc",
            "20261218T100000Z-0123ABCD",
            "20261218T100000Z-0123abcd\n",
            "x" * 5000,
            123,
        ):
            with self.subTest(run_id=run_id):
                self.recusa(relatorio(run_id=run_id))

    def test_horario_fora_do_formato_utc_ou_fim_antes_do_inicio_e_recusado(self):
        for campo, valor in (
            ("inicio", "2026-12-18 10:00:00"),
            ("inicio", "2026-1-8T10:00:00Z"),
            ("inicio", "2026-12-18T10:00:00+03:00"),
            ("fim", "2026-13-18T10:00:00Z"),
            ("fim", "2026-12-18T09:59:59Z"),
            ("fim", None),
        ):
            with self.subTest(campo=campo, valor=valor):
                self.recusa(relatorio(**{campo: valor}))

    def test_status_desconhecido_e_recusado(self):
        self.recusa(relatorio(status="hackeado"))

    def test_contagem_negativa_booleana_texto_ou_gigante_e_recusada(self):
        for valor in (-1, True, "3", 3.0, 10**12):
            with self.subTest(valor=valor):
                dados = relatorio()
                dados["contagens"]["entregas"] = valor
                self.recusa(dados)

    def test_avisos_com_excesso_de_itens_ou_texto_gigante_sao_recusados(self):
        self.recusa(relatorio(avisos=["a"] * (MAX_AVISOS + 1)))
        self.recusa(relatorio(avisos=["a" * 201]))
        self.recusa(relatorio(avisos=[1]))
        self.recusa(relatorio(avisos="e-mail não enviado"))

    def test_excesso_de_rejeicoes_e_recusado(self):
        uma = relatorio()["rejeicoes"][0]
        self.assertEqual(
            len(
                validar_relatorio(relatorio(rejeicoes=[uma] * MAX_REJEICOES))[
                    "rejeicoes"
                ]
            ),
            MAX_REJEICOES,
        )
        self.recusa(relatorio(rejeicoes=[uma] * (MAX_REJEICOES + 1)))

    def test_campo_de_rejeicao_com_tipo_errado_ou_gigante_e_recusado(self):
        for campo, valor in (
            ("linha", "4"),
            ("linha", -1),
            ("linha", True),
            ("campo", "c" * 65),
            ("valor", "v" * 201),
            ("valor", None),
            ("motivo", "m" * 201),
        ):
            with self.subTest(campo=campo):
                dados = relatorio()
                dados["rejeicoes"][0][campo] = valor
                self.recusa(dados)

    def test_rejeicao_que_nao_e_objeto_e_recusada(self):
        self.recusa(relatorio(rejeicoes=["x"]))

    def test_caractere_invisivel_no_texto_vira_escape(self):
        dados = relatorio(avisos=["aviso\u202e"])
        dados["rejeicoes"][0]["valor"] = "ABC\u0000\u2028"
        validado = validar_relatorio(dados)
        self.assertEqual(validado["avisos"], ["aviso\\u202e"])
        self.assertEqual(validado["rejeicoes"][0]["valor"], "ABC\\u0000\\u2028")

    def test_health_com_formato_errado_e_recusado(self):
        for campo, valor in (
            ("estado", "otimo"),
            ("cpu", 101),
            ("cpu", -0.1),
            ("cpu", float("nan")),
            ("cpu", float("inf")),
            ("cpu", 10**400),
            ("memoria", -(10**400)),
            ("disco_livre", 10**400),
            ("cpu", True),
            ("alertas", ["rede"]),
            ("alertas", ["cpu", "cpu"]),
            ("falha", "f" * 201),
            ("alerta_nao_enviado", 0),
        ):
            with self.subTest(campo=campo, valor=valor):
                self.recusa(relatorio(health=HEALTH | {campo: valor}))
        self.recusa(relatorio(health=HEALTH | {"host": "maquina"}))
        self.recusa(relatorio(health=[]))

    def test_motivo_de_recusa_e_constante_sem_dado_recebido(self):
        motivo = self.recusa(relatorio(run_id="<script>alert(1)</script>"))
        self.assertNotIn("script", motivo)


if __name__ == "__main__":
    unittest.main()

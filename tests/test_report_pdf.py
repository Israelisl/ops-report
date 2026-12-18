import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from ops_report import report_pdf
from ops_report.images import ImagemProcessada, RejeicaoImagem, ResultadoImagens
from ops_report.models import Entrega, Rejeicao
from ops_report.validation import FalhaTecnica, ResultadoValidacao

RUN_ID = "20261217T060000Z-ab12"
DATA = date(2026, 12, 17)


def entrega(id_: int, peso: str = "10.00", frete: str = "100.00") -> Entrega:
    return Entrega(
        id=id_,
        data=date(2026, 12, 1),
        placa="ABC1D23",
        motorista="Ana Souza",
        origem="Santos",
        destino="Campinas",
        nf=f"{id_:09d}",
        peso_kg=Decimal(peso),
        valor_frete=Decimal(frete),
        status="entregue",
        foto_comprovante="comprovante_001.jpg",
    )


def resumo_log(falha=None) -> dict:
    return {
        "linhas": 0,
        "por_nivel": {"INFO": 0, "WARNING": 0, "ERROR": 0},
        "erros_por_tipo": {},
        "erros_por_hora": {},
        "fora_do_padrao": 0,
        "amostras_fora_do_padrao": [],
        "falha": falha,
    }


def preparar(validacao=None, resumo=None, imagens=None):
    return report_pdf.preparar_dados(
        RUN_ID,
        DATA,
        validacao or ResultadoValidacao(),
        resumo or resumo_log(),
        imagens or ResultadoImagens(),
    )


class TestePrepararDados(unittest.TestCase):
    def test_totais_somam_validas_rejeitadas_e_falhas(self):
        validacao = ResultadoValidacao(
            validas=[entrega(1, "10.50", "100.00"), entrega(2, "2.25", "50.10")],
            rejeicoes=[
                Rejeicao(3, "placa", "ABC12", "formato inválido"),
                Rejeicao(3, "nf", "12", "formato inválido"),
                Rejeicao(4, "status", "extraviada", "status não permitido"),
            ],
            falhas=[FalhaTecnica(5, "caractere NUL")],
        )
        totais = preparar(validacao).totais
        self.assertEqual(totais.entregas, 5)
        self.assertEqual(totais.validas, 2)
        self.assertEqual(totais.rejeitadas, 2)
        self.assertEqual(totais.falhas, 1)
        self.assertEqual(totais.peso_total, Decimal("12.75"))
        self.assertEqual(totais.frete_total, Decimal("150.10"))

    def test_lote_vazio_tem_totais_zerados(self):
        totais = preparar().totais
        self.assertEqual(
            (totais.entregas, totais.validas, totais.rejeitadas, totais.falhas),
            (0, 0, 0, 0),
        )
        self.assertEqual(totais.peso_total, Decimal("0"))
        self.assertEqual(totais.frete_total, Decimal("0"))

    def test_guarda_run_id_data_e_resumo_do_log(self):
        resumo = resumo_log("arquivo de log não encontrado")
        dados = preparar(resumo=resumo)
        self.assertEqual(dados.run_id, RUN_ID)
        self.assertEqual(dados.data, DATA)
        self.assertIs(dados.resumo_log, resumo)

    def test_rejeicoes_acima_do_limite_sao_cortadas_e_contadas(self):
        total = report_pdf.MAX_REJEICOES_PDF + 7
        validacao = ResultadoValidacao(
            rejeicoes=[
                Rejeicao(i, "placa", "X", "formato inválido") for i in range(total)
            ]
        )
        dados = preparar(validacao)
        self.assertEqual(len(dados.rejeicoes), report_pdf.MAX_REJEICOES_PDF)
        self.assertEqual(dados.rejeicoes_omitidas, 7)
        self.assertEqual(dados.rejeicoes[0].linha, 0)

    def test_miniaturas_vem_das_fotos_processadas_com_limite(self):
        total = report_pdf.MAX_MINIATURAS + 3
        imagens = ResultadoImagens(
            processadas=[
                ImagemProcessada(f"f{i}.jpg", Path(f"f{i}.jpg"), Path(f"m{i}.jpg"))
                for i in range(total)
            ],
            rejeicoes=[RejeicaoImagem("x.png", "imagem corrompida")],
        )
        dados = preparar(imagens=imagens)
        self.assertEqual(len(dados.miniaturas), report_pdf.MAX_MINIATURAS)
        self.assertEqual(dados.miniaturas[0], ("f0.jpg", Path("m0.jpg")))
        self.assertEqual(dados.miniaturas_omitidas, 3)
        self.assertEqual(dados.fotos_recusadas, 1)


class TesteNomeArquivo(unittest.TestCase):
    def test_segue_o_padrao_com_data_e_run_id(self):
        self.assertEqual(
            report_pdf.nome_arquivo(RUN_ID, DATA),
            f"relatorio-2026-12-17-{RUN_ID}.pdf",
        )

    def test_run_id_que_escaparia_da_pasta_e_recusado(self):
        for run_id in ("", "../x", "a/b", "a b", "x" * 65, "abc\n", ".."):
            with self.subTest(run_id=run_id):
                with self.assertRaises(ValueError):
                    report_pdf.nome_arquivo(run_id, DATA)


if __name__ == "__main__":
    unittest.main()

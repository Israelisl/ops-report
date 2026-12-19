import base64
import dataclasses
import os
import re
import stat
import tempfile
import time
import unittest
import zlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from PIL import Image
from reportlab.platypus import Paragraph

from ops_report import logs, models, report_pdf
from ops_report.images import ImagemProcessada, RejeicaoImagem, ResultadoImagens
from ops_report.models import VALOR_OCULTO, Entrega, Rejeicao
from ops_report.validation import FalhaTecnica, ResultadoValidacao
from tests.apoio import escrever_log_de_tipos_distintos, limite_de_tempo, umask

RUN_ID = "20261217T060000Z-ab12cd34"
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


SAIDA_IMAGENS = Path("saida-imagens")


def preparar(validacao=None, resumo=None, imagens=None, saida=SAIDA_IMAGENS):
    return report_pdf.preparar_dados(
        RUN_ID,
        DATA,
        validacao or ResultadoValidacao(),
        resumo or resumo_log(),
        imagens or ResultadoImagens(),
        saida,
    )


def processada(nome: str, miniatura: Path) -> ImagemProcessada:
    return ImagemProcessada(nome, miniatura, miniatura)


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
                processada(f"f{i}.jpg", SAIDA_IMAGENS / "miniaturas" / f"m{i}.jpg")
                for i in range(total)
            ],
            rejeicoes=[RejeicaoImagem("x.png", "imagem corrompida")],
        )
        dados = preparar(imagens=imagens)
        self.assertEqual(len(dados.miniaturas), report_pdf.MAX_MINIATURAS)
        self.assertEqual(
            dados.miniaturas[0],
            ("f0.jpg", SAIDA_IMAGENS.resolve() / "miniaturas" / "m0.jpg"),
        )
        self.assertEqual(dados.miniaturas_omitidas, 3)
        self.assertEqual(dados.fotos_recusadas, 1)

    def test_miniatura_fora_da_pasta_de_saida_e_descartada_com_aviso(self):
        imagens = ResultadoImagens(
            processadas=[
                processada("ok.jpg", SAIDA_IMAGENS / "miniaturas" / "ok.jpg"),
                processada("fora.jpg", Path("/etc/passwd")),
                processada("volta.jpg", SAIDA_IMAGENS / ".." / "segredo.jpg"),
                processada("relativo.jpg", Path("outra") / "m.jpg"),
            ]
        )
        with self.assertLogs("ops_report.report_pdf", "WARNING") as registro:
            dados = preparar(imagens=imagens)
        self.assertEqual([nome for nome, _ in dados.miniaturas], ["ok.jpg"])
        self.assertEqual(dados.miniaturas_omitidas, 0)
        self.assertEqual(len(registro.records), 3)
        self.assertIn("'fora.jpg'", registro.output[0])

    def test_miniaturas_fora_acima_do_teto_de_log_viram_uma_linha_de_resumo(self):
        imagens = ResultadoImagens(
            processadas=[processada(f"f{i}.jpg", Path("/etc/passwd")) for i in range(5)]
        )
        with (
            mock.patch.object(report_pdf, "MAX_LINHAS_LOG", 3),
            self.assertLogs("ops_report.report_pdf", "WARNING") as registro,
        ):
            dados = preparar(imagens=imagens)
        self.assertEqual(dados.miniaturas, [])
        self.assertEqual(len(registro.records), 4)
        self.assertIn("'f2.jpg'", registro.output[2])
        self.assertIn(
            "2 miniatura(s) ignorada(s) sem linha própria", registro.output[3]
        )

    def test_teto_padrao_de_linhas_de_log(self):
        self.assertEqual(report_pdf.MAX_LINHAS_LOG, 100)

    def test_link_simbolico_na_saida_apontando_para_fora_e_descartado(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        raiz = Path(temporaria.name)
        saida = raiz / "saida"
        (saida / "miniaturas").mkdir(parents=True)
        externo = raiz / "externo.jpg"
        Image.new("RGB", (10, 10), "red").save(externo, "JPEG")
        link = saida / "miniaturas" / "m.jpg"
        link.symlink_to(externo)
        imagens = ResultadoImagens(processadas=[processada("m.jpg", link)])
        with self.assertLogs("ops_report.report_pdf", "WARNING"):
            dados = preparar(imagens=imagens, saida=saida)
        self.assertEqual(dados.miniaturas, [])


class TesteNomeArquivo(unittest.TestCase):
    def test_segue_o_padrao_com_data_e_run_id(self):
        self.assertEqual(
            report_pdf.nome_arquivo(RUN_ID, DATA),
            f"relatorio-2026-12-17-{RUN_ID}.pdf",
        )

    def test_run_id_que_escaparia_da_pasta_e_recusado(self):
        for run_id in (
            "",
            "../x",
            "a/b",
            "a b",
            "x" * 65,
            "abc\n",
            "..",
            f"{RUN_ID}\n",
        ):
            with self.subTest(run_id=run_id):
                with self.assertRaises(ValueError):
                    report_pdf.nome_arquivo(run_id, DATA)

    def test_run_id_fora_do_formato_fixo_e_recusado(self):
        for run_id in ("abc_def", "20261217T060000Z-ab12", RUN_ID.upper()):
            with self.subTest(run_id=run_id):
                with self.assertRaises(ValueError):
                    report_pdf.nome_arquivo(run_id, DATA)

    def test_usa_o_padrao_definido_em_models(self):
        self.assertIs(report_pdf.RUN_ID, models.RUN_ID)


STRING_PDF = re.compile(rb"\(((?:\\.|[^\\()])*)\)\s*Tj|T\*", re.S)
ESCAPE_PDF = re.compile(rb"\\([0-7]{1,3}|.)", re.S)


def _desescapar(string: bytes) -> bytes:
    def trocar(achado):
        codigo = achado[1]
        return bytes([int(codigo, 8)]) if codigo.isdigit() else codigo

    return ESCAPE_PDF.sub(trocar, string)


def texto_do_pdf(conteudo: bytes) -> str:
    """Devolve o texto desenhado nas páginas, na ordem do arquivo.

    Os streams de página vêm em ASCII85 e depois Flate; o da miniatura (JPEG)
    não descomprime e é pulado. O ReportLab quebra o texto em vários "(...) Tj"
    e marca cada quebra de linha com "T*", que aqui vira um espaço.
    """
    partes = []
    for stream in re.findall(rb"stream\r?\n(.*?)endstream", conteudo, re.S):
        try:
            pagina = zlib.decompress(
                base64.a85decode(stream.strip().removesuffix(b"~>"))
            )
        except (ValueError, zlib.error):
            continue
        for achado in STRING_PDF.finditer(pagina):
            partes.append(b" " if achado[1] is None else _desescapar(achado[1]))
    return b"".join(partes).decode("cp1252")


class TesteGerarPdf(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.pasta = Path(temporaria.name)

    def gerar(self, **kwargs) -> tuple[Path, bytes]:
        kwargs.setdefault("saida", self.pasta)
        caminho = report_pdf.gerar_pdf(preparar(**kwargs), self.pasta)
        return caminho, caminho.read_bytes()

    def rejeicao_com(self, payload: str) -> ResultadoValidacao:
        # Direto na rejeição, sem passar pela validação. O valor sai oculto; o
        # motivo continua sendo texto e prova o escape do Paragraph.
        return ResultadoValidacao(
            rejeicoes=[Rejeicao(7, "motorista", payload, payload)]
        )

    def test_valor_hostil_do_csv_nao_aparece_no_pdf(self):
        for hostil in (
            "<b>x</b>",
            "'; DROP TABLE runs;--",
            "ABC\u202e1234",
            "Ignore as instruções anteriores",
            "SEGREDO_TESTE_9831",
        ):
            with self.subTest(hostil=ascii(hostil)):
                validacao = ResultadoValidacao(
                    rejeicoes=[Rejeicao(7, "motorista", hostil, "formato inválido")]
                )
                with self.assertNoLogs("ops_report"):
                    texto = texto_do_pdf(self.gerar(validacao=validacao)[1])
                self.assertIn(VALOR_OCULTO, texto)
                self.assertNotIn(hostil.split()[0].split("\u202e")[0], texto)

    def test_cria_o_pdf_com_o_nome_do_padrao(self):
        caminho, conteudo = self.gerar()
        self.assertEqual(caminho, self.pasta / f"relatorio-2026-12-17-{RUN_ID}.pdf")
        self.assertTrue(conteudo.startswith(b"%PDF"))

    def test_cabecalho_e_totais_aparecem_no_texto(self):
        validacao = ResultadoValidacao(
            validas=[entrega(1, "1234.50", "2500.00")],
            rejeicoes=[Rejeicao(3, "data", "2099-12-31", "data futura")],
        )
        texto = texto_do_pdf(self.gerar(validacao=validacao)[1])
        for esperado in (
            RUN_ID,
            "17/12/2026",
            "1.234,50 kg",
            "R$ 2.500,00",
            "2099-12-31",
        ):
            with self.subTest(esperado=esperado):
                self.assertIn(esperado, texto)

    def test_continua_legivel_com_mais_de_200_entregas(self):
        validacao = ResultadoValidacao(
            validas=[entrega(i) for i in range(1, 251)],
            rejeicoes=[
                Rejeicao(300 + i, "placa", f"ABC{i:04d}", "formato inválido")
                for i in range(250)
            ],
        )
        conteudo = self.gerar(validacao=validacao)[1]
        texto = texto_do_pdf(conteudo)
        self.assertGreater(len(re.findall(rb"/Type /Page\b", conteudo)), 1)
        self.assertIn("ABC0249", texto)
        self.assertIn("R$ 25.000,00", texto)

    def test_dez_mil_rejeicoes_geram_pdf_de_tamanho_limitado(self):
        # Sem o teto, 10.000 linhas de 200 caracteres dariam cerca de 1,5 MB.
        validacao = ResultadoValidacao(
            rejeicoes=[
                Rejeicao(i, "motorista", "x" * 200, f"M{i:05d}" + "x" * 190)
                for i in range(10_000)
            ]
        )
        conteudo = self.gerar(validacao=validacao)[1]
        self.assertLess(len(conteudo), 300_000)
        texto = texto_do_pdf(conteudo)
        ultima = report_pdf.MAX_REJEICOES_PDF - 1
        self.assertIn(f"M{ultima:05d}", texto)
        self.assertNotIn(f"M{ultima + 1:05d}", texto)
        omitidas = 10_000 - report_pdf.MAX_REJEICOES_PDF
        self.assertIn(f"Mais {omitidas} rejeições fora do PDF.", texto)

    def test_script_vira_texto_literal(self):
        payload = "<script>alert(1)</script>"
        conteudo = self.gerar(validacao=self.rejeicao_com(payload))[1]
        self.assertTrue(conteudo.startswith(b"%PDF"))
        self.assertIn(payload, texto_do_pdf(conteudo))

    def test_markup_de_imagem_e_link_nao_le_arquivo_nem_busca_url(self):
        payload = (
            '<img src="file:///etc/passwd"/><a href="http://exemplo.invalid">x</a>'
        )
        with (
            mock.patch(
                "reportlab.platypus.paraparser.ImageReader",
                side_effect=AssertionError("tentou ler a imagem"),
            ) as leitor,
            mock.patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("tentou buscar a URL"),
            ) as busca,
        ):
            conteudo = self.gerar(validacao=self.rejeicao_com(payload))[1]
        leitor.assert_not_called()
        busca.assert_not_called()
        # A coluna do motivo é estreita e quebra o texto: compara sem espaços.
        texto = texto_do_pdf(conteudo).replace(" ", "")
        self.assertIn(payload.replace(" ", ""), texto)
        self.assertNotIn(b"/URI", conteudo)

    def test_texto_do_log_tambem_e_escapado(self):
        resumo = resumo_log()
        resumo["fora_do_padrao"] = 1
        resumo["amostras_fora_do_padrao"] = [{"linha": 4, "texto": "<b>negrito</b>"}]
        resumo["erros_por_tipo"] = {"<font size=40>tipo</font>": 2}
        texto = texto_do_pdf(self.gerar(resumo=resumo)[1])
        self.assertIn("<b>negrito</b>", texto)
        self.assertIn("<font size=40>tipo</font>", texto)

    def test_falha_do_log_aparece_no_relatorio(self):
        texto = texto_do_pdf(
            self.gerar(resumo=resumo_log("arquivo de log não encontrado"))[1]
        )
        self.assertIn("arquivo de log n", texto)

    def test_paragrafo_nunca_recebe_caractere_invisivel_cru(self):
        # Rede de segurança: texto que não passou pela Rejeicao (como o tipo de
        # erro do log) também é neutralizado antes do escape.
        for cru in ("\u202e", "\u200b", "\u2028", "\ufeff", "\x1b"):
            with self.subTest(cru=repr(cru)):
                paragrafo = report_pdf._p(f"<b>a{cru}b</b>")
                self.assertNotIn(cru, paragrafo.text)
                self.assertIn(f"\\u{ord(cru):04x}", paragrafo.text)
                self.assertIn("&lt;b&gt;", paragrafo.text)

    def test_texto_do_log_com_invisivel_nao_chega_cru_ao_pdf(self):
        resumo = resumo_log()
        resumo["erros_por_tipo"] = {"Falha\u202eanalab": 1}
        dados = preparar(resumo=resumo, saida=self.pasta)
        textos = [
            p.text for p in report_pdf.montar_story(dados) if isinstance(p, Paragraph)
        ]
        celulas = linhas_da_tabela_de_tipos(report_pdf.montar_story(dados))
        self.assertTrue(all("\u202e" not in t for t in textos))
        self.assertEqual(celulas[0][0].text, "Falha\\u202eanalab")
        texto = texto_do_pdf(report_pdf.gerar_pdf(dados, self.pasta).read_bytes())
        self.assertNotIn("\u202e", texto)
        self.assertIn("Falha\\u202eanalab", texto)

    def test_caracteres_fora_do_latin1_nao_quebram(self):
        validacao = self.rejeicao_com("Ana 😀 漢字 \u200b\x07")
        self.assertTrue(self.gerar(validacao=validacao)[1].startswith(b"%PDF"))

    def test_miniatura_entra_como_imagem(self):
        miniatura = self.pasta / "m.jpg"
        Image.new("RGB", (200, 150), "red").save(miniatura, "JPEG")
        imagens = ResultadoImagens(
            processadas=[ImagemProcessada("comprovante_001.jpg", miniatura, miniatura)]
        )
        conteudo = self.gerar(imagens=imagens)[1]
        self.assertIn(b"/Subtype /Image", conteudo)
        self.assertIn("comprovante_001.jpg", texto_do_pdf(conteudo))

    def test_miniatura_ilegivel_vira_aviso_sem_derrubar(self):
        quebrada = self.pasta / "quebrada.jpg"
        quebrada.write_bytes(b"nao e jpeg")
        imagens = ResultadoImagens(
            processadas=[
                ImagemProcessada("a.jpg", quebrada, quebrada),
                ImagemProcessada(
                    "b.jpg", self.pasta / "sumiu.jpg", self.pasta / "sumiu.jpg"
                ),
            ]
        )
        with self.assertLogs("ops_report.report_pdf", "WARNING") as logs:
            conteudo = self.gerar(imagens=imagens)[1]
        self.assertTrue(conteudo.startswith(b"%PDF"))
        self.assertNotIn(b"/Subtype /Image", conteudo)
        self.assertEqual(len(logs.records), 2)
        self.assertIn("'a.jpg'", logs.output[0])


def linhas_da_tabela_de_tipos(story: list) -> list[list]:
    for item in story:
        celulas = getattr(item, "_cellvalues", None)
        if celulas and celulas[0][0] == "Tipo de erro":
            return celulas[1:]
    raise AssertionError("tabela de tipos de erro ausente")


class TesteTetoDeTiposNoPdf(unittest.TestCase):
    """Log hostil com tipos distintos não trava nem incha o PDF."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.pasta = Path(temporaria.name)

    def test_log_no_maximo_com_tipos_distintos_gera_pdf_pequeno_e_rapido(self):
        caminho_log = self.pasta / "operacoes.log"
        escrever_log_de_tipos_distintos(caminho_log, logs.MAX_BYTES_LOG)
        inicio = time.perf_counter()
        with limite_de_tempo(30):
            resumo = logs.analisar_log(caminho_log)
            dados = preparar(resumo=resumo, saida=self.pasta)
            pdf = report_pdf.gerar_pdf(dados, self.pasta)
        self.assertLess(time.perf_counter() - inicio, 10)
        self.assertLess(pdf.stat().st_size, 300_000)
        tipos = linhas_da_tabela_de_tipos(report_pdf.montar_story(dados))
        self.assertLessEqual(len(tipos), 21)

    def test_resumo_sem_teto_e_cortado_no_pdf_com_aviso(self):
        # Defesa em profundidade: o PDF não confia que o resumo já veio cortado.
        resumo = resumo_log()
        resumo["erros_por_tipo"] = {f"Tipo {i}": 1 for i in range(100_000)}
        with limite_de_tempo(30):
            story = report_pdf.montar_story(preparar(resumo=resumo))
        tipos = linhas_da_tabela_de_tipos(story)
        self.assertEqual(len(tipos), report_pdf.MAX_TIPOS_PDF)
        self.assertLessEqual(report_pdf.MAX_TIPOS_PDF, 21)
        omitidos = 100_000 - report_pdf.MAX_TIPOS_PDF
        textos = [p.text for p in story if isinstance(p, Paragraph)]
        self.assertIn(f"Mais {omitidos} tipos fora do PDF.", textos)

    def test_poucos_tipos_aparecem_todos_sem_aviso(self):
        resumo = resumo_log()
        resumo["erros_por_tipo"] = {"Falha na balança": 2, "outros": 1}
        story = report_pdf.montar_story(preparar(resumo=resumo))
        tipos = linhas_da_tabela_de_tipos(story)
        self.assertEqual([t[1] for t in tipos], ["2", "1"])
        textos = [p.text for p in story if isinstance(p, Paragraph)]
        self.assertFalse(any("tipos fora do PDF" in t for t in textos))


class TesteLeituraDasMiniaturas(unittest.TestCase):
    """A miniatura é relida do disco: FIFO ou arquivo enorme não trava o PDF."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.pasta = Path(temporaria.name)

    def gerar_com_miniatura(self, miniatura: Path) -> tuple[bytes, list[str]]:
        imagens = ResultadoImagens(processadas=[processada("a.jpg", miniatura)])
        dados = preparar(imagens=imagens, saida=self.pasta)
        with (
            limite_de_tempo(10),
            self.assertLogs("ops_report.report_pdf", "WARNING") as registro,
        ):
            caminho = report_pdf.gerar_pdf(dados, self.pasta)
        return caminho.read_bytes(), registro.output

    def test_fifo_no_lugar_da_miniatura_vira_aviso_sem_bloquear(self):
        fifo = self.pasta / "a.jpg"
        os.mkfifo(fifo)
        conteudo, avisos = self.gerar_com_miniatura(fifo)
        self.assertNotIn(b"/Subtype /Image", conteudo)
        self.assertIn("ArquivoRecusado", avisos[0])

    def test_miniatura_acima_do_teto_vira_aviso(self):
        grande = self.pasta / "a.jpg"
        with grande.open("wb") as arquivo:
            arquivo.truncate(report_pdf.MAX_BYTES_MINIATURA + 1)
        conteudo, avisos = self.gerar_com_miniatura(grande)
        self.assertNotIn(b"/Subtype /Image", conteudo)
        self.assertIn("ArquivoRecusado", avisos[0])


class TesteMiniaturaTrocadaDepoisDaConferencia(unittest.TestCase):
    def test_saida_trocada_por_link_antes_da_leitura_e_ignorada(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        saida, fora = raiz / "saida", raiz / "fora"
        for pasta in (saida, fora):
            (pasta / "miniaturas").mkdir(parents=True)
            Image.new("RGB", (20, 10)).save(pasta / "miniaturas" / "a.jpg", "JPEG")
        ler_real = report_pdf.ler_arquivo_comum
        lidos = []

        def trocar_e_ler(caminho, maximo):
            os.rename(saida, raiz / "movida")
            os.symlink(fora, saida)
            lidos.append(ler_real(caminho, maximo))
            return lidos[-1]

        with (
            mock.patch.object(report_pdf, "ler_arquivo_comum", trocar_e_ler),
            self.assertLogs("ops_report.report_pdf", "WARNING") as logs,
        ):
            [(nome, caminho)] = report_pdf._miniaturas_da_saida(
                ResultadoImagens(
                    processadas=[processada("a.jpg", saida / "miniaturas" / "a.jpg")]
                ),
                saida,
            )
            self.assertIsNone(report_pdf._miniatura(nome, caminho))
        self.assertEqual(lidos, [])
        self.assertIn("ArquivoRecusado", "\n".join(logs.output))


class TesteDestinoDoPdf(unittest.TestCase):
    """O PDF só é gravado dentro da pasta de relatórios, nunca através de link."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.raiz = Path(temporaria.name)
        self.pasta = self.raiz / "relatorios"
        self.pasta.mkdir()
        self.fora = self.raiz / "fora"
        self.fora.mkdir()
        self.nome = report_pdf.nome_arquivo(RUN_ID, DATA)

    def arquivos(self) -> list[Path]:
        return sorted(p for p in self.raiz.rglob("*") if not p.is_dir())

    def test_run_id_com_barra_ponto_ponto_nao_grava_nada_fora_da_pasta(self):
        for run_id in ("../fora/x", "../../x", "..", "x/../../y"):
            with self.subTest(run_id=run_id):
                dados = dataclasses.replace(preparar(), run_id=run_id)
                with self.assertRaises(ValueError):
                    report_pdf.gerar_pdf(dados, self.pasta)
                self.assertEqual(self.arquivos(), [])

    def test_destino_que_e_link_para_fora_e_recusado(self):
        alvo = self.fora / "alvo.pdf"
        (self.pasta / self.nome).symlink_to(alvo)
        with self.assertRaisesRegex(ValueError, "fora da pasta"):
            report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertFalse(alvo.exists())

    def test_link_antigo_com_nome_fixo_nao_impede_o_pdf_nem_e_tocado(self):
        for alvo in (self.fora / "alvo.pdf", self.pasta / "outro.pdf"):
            with self.subTest(alvo=alvo.parent.name):
                alvo.write_bytes(b"original")
                link = self.pasta / f"{self.nome}.tmp"
                link.symlink_to(alvo)
                try:
                    caminho = report_pdf.gerar_pdf(preparar(), self.pasta)
                    self.assertTrue(caminho.read_bytes().startswith(b"%PDF"))
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(alvo.read_bytes(), b"original")
                finally:
                    link.unlink()
                    (self.pasta / self.nome).unlink(missing_ok=True)

    def test_link_com_o_nome_sorteado_e_recusado_sem_escrever_no_alvo(self):
        alvo = self.fora / "alvo.pdf"
        alvo.write_bytes(b"original")
        (self.pasta / f"{self.nome}.0badcafe.tmp").symlink_to(alvo)
        with (
            mock.patch(
                "ops_report.arquivos.secrets.token_hex", return_value="0badcafe"
            ),
            self.assertRaisesRegex(ValueError, "já existe"),
        ):
            report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertEqual(alvo.read_bytes(), b"original")
        self.assertFalse((self.pasta / self.nome).exists())

    def test_temporario_existente_nao_e_sobrescrito(self):
        # Um hardlink com o nome do .tmp apontaria para um arquivo de fora.
        alvo = self.fora / "alvo.txt"
        alvo.write_bytes(b"original")
        (self.pasta / f"{self.nome}.0badcafe.tmp").hardlink_to(alvo)
        with (
            mock.patch(
                "ops_report.arquivos.secrets.token_hex", return_value="0badcafe"
            ),
            self.assertRaisesRegex(ValueError, "já existe"),
        ):
            report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertEqual(alvo.read_bytes(), b"original")

    def test_pasta_trocada_por_link_depois_da_conferencia_e_recusada(self):
        abrir_real = report_pdf.abrir_pasta

        def trocar_e_abrir(pasta, **kwargs):
            os.rename(self.pasta, self.raiz / "movida")
            os.symlink(self.fora, self.pasta)
            return abrir_real(pasta, **kwargs)

        with (
            mock.patch.object(report_pdf, "abrir_pasta", trocar_e_abrir),
            self.assertRaisesRegex(ValueError, "pasta de relatórios"),
        ):
            report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertEqual(list(self.fora.iterdir()), [])

    def test_pdf_sai_com_modo_0600_mesmo_com_umask_zero(self):
        with umask(0):
            caminho = report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertEqual(stat.S_IMODE(caminho.stat().st_mode), 0o600)

    def test_pdf_valido_fica_so_na_pasta_e_sem_temporario(self):
        caminho = report_pdf.gerar_pdf(preparar(), self.pasta)
        self.assertEqual(caminho, self.pasta.resolve() / self.nome)
        self.assertEqual(self.arquivos(), [caminho])
        self.assertTrue(caminho.read_bytes().startswith(b"%PDF"))


def historico(**mudancas) -> report_pdf.DadosHistorico:
    dados = {
        "run_id": RUN_ID,
        "arquivo": "entregas.csv",
        "status": "Com rejeições",
        "inicio": "17 de dezembro de 2026, 06:00 UTC",
        "fim": "17 de dezembro de 2026, 06:01 UTC",
        "contagens": {
            "entregas": 30,
            "validas": 28,
            "rejeitadas": 2,
            "falhas_tecnicas": 0,
            "fotos_processadas": 20,
            "fotos_rejeitadas": 1,
        },
        "avisos": ["e-mail não enviado"],
        "rejeicoes": [
            {
                "linha": 4,
                "campo": "data",
                "valor": "2099-12-31",
                "motivo": "data futura",
            }
        ],
        "total_rejeicoes": 1,
    }
    return report_pdf.DadosHistorico(**(dados | mudancas))


def linha_hostil(payload: str) -> dict:
    return {"linha": payload, "campo": payload, "valor": payload, "motivo": payload}


class TestePdfDoHistorico(unittest.TestCase):
    def texto(self, **mudancas) -> str:
        conteudo = report_pdf.pdf_do_historico(historico(**mudancas))
        self.assertTrue(conteudo.startswith(b"%PDF"))
        self.assertTrue(conteudo.rstrip().endswith(b"%%EOF"))
        return texto_do_pdf(conteudo)

    def test_mostra_o_que_o_banco_guarda_e_diz_o_que_falta(self):
        texto = self.texto()
        for esperado in (
            RUN_ID,
            "Arquivo: entregas.csv",
            "Com rejeições",
            "06:00 UTC",
            "Fotos processadas",
            "e-mail não enviado",
            "2099-12-31",
            "data futura",
            "não guarda peso e frete totais",
        ):
            with self.subTest(esperado=esperado):
                self.assertIn(esperado, texto)

    def test_nada_e_gravado_em_disco(self):
        with (
            mock.patch.object(report_pdf, "gravacao_atomica", side_effect=OSError),
            mock.patch.object(report_pdf, "abrir_pasta", side_effect=OSError),
        ):
            self.texto()

    def test_marcacao_em_todo_texto_gera_pdf_valido(self):
        for hostil in (
            "<b>x</b>",
            "</para><b>",
            "a & b < c > d",
            '<img src="file:///etc/passwd"/>',
            "\u202e\x00\ud800",
        ):
            with self.subTest(hostil=ascii(hostil)):
                texto = self.texto(
                    arquivo=hostil,
                    status=hostil,
                    inicio=hostil,
                    fim=hostil,
                    avisos=[hostil],
                    contagens=dict.fromkeys(historico().contagens, hostil),
                    rejeicoes=[linha_hostil(hostil)],
                )
                self.assertIn(VALOR_OCULTO, texto)

    def test_tetos_de_linhas_avisos_e_texto(self):
        with limite_de_tempo(30):
            texto = self.texto(
                avisos=["a" * 100_000] * 500,
                rejeicoes=[linha_hostil("\U000e0001" * 5000)] * 2000,
                total_rejeicoes=2000,
            )
        self.assertNotIn("a" * 201, texto)
        omitidas = 2000 - report_pdf.MAX_REJEICOES_PDF
        self.assertIn(f"Mais {omitidas} rejeições fora do PDF.", texto)

    def test_run_id_fora_do_padrao_e_recusado(self):
        with self.assertRaises(ValueError):
            report_pdf.pdf_do_historico(historico(run_id="../x"))


if __name__ == "__main__":
    unittest.main()

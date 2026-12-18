import os
import random
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from ops_report import arquivos, generator, logs
from tests.apoio import (
    escrever_log_de_tipos_distintos,
    limite_de_tempo,
    stat_falso,
)


class TesteInterpretarLinha(unittest.TestCase):
    def test_linha_do_gerador_vira_grupos_nomeados(self):
        registro = logs.interpretar_linha(
            "2026-12-01 06:15:42 ERROR Falha na balança: sem resposta da balança 2"
        )
        self.assertEqual(
            registro,
            {
                "data": "2026-12-01",
                "hora": "06:15:42",
                "nivel": "ERROR",
                "mensagem": "Falha na balança: sem resposta da balança 2",
            },
        )

    def test_os_tres_niveis_sao_aceitos(self):
        for nivel in ("INFO", "WARNING", "ERROR"):
            with self.subTest(nivel=nivel):
                registro = logs.interpretar_linha(f"2026-12-01 07:00:00 {nivel} ok")
                self.assertEqual(registro["nivel"], nivel)

    def test_linhas_fora_do_padrao_devolvem_none(self):
        casos = (
            "",
            "texto solto",
            "2026-12-01 06:15:42 DEBUG nível desconhecido",
            "2026-12-01 06:15:42 info nível em minúsculas",
            "2026-12-01 06:15:42 ERROR",
            "2026-12-01 06:15:42 ERROR ",
            "2026-12-01T06:15:42 ERROR separador ISO",
            "01/12/2026 06:15:42 ERROR data em outro formato",
            " 2026-12-01 06:15:42 ERROR espaço no início",
            "2026-12-01 06:15:42  ERROR espaço duplo",
            "2026-12-01 06:15:42 ERROR controle \x1b[31m no texto",
            "2026-12-01 06:15:42 ERROR " + "x" * logs.TAMANHO_MAXIMO_LINHA,
        )
        for linha in casos:
            with self.subTest(linha=linha[:60]):
                self.assertIsNone(logs.interpretar_linha(linha))

    def test_data_ou_hora_inexistente_fica_fora_do_padrao(self):
        for linha in (
            "2026-02-30 06:00:00 INFO dia que não existe",
            "2026-12-01 24:00:00 INFO hora que não existe",
            "2026-12-01 06:60:00 INFO minuto que não existe",
        ):
            with self.subTest(linha=linha):
                self.assertIsNone(logs.interpretar_linha(linha))


class TesteTipoErro(unittest.TestCase):
    def test_tipo_e_o_texto_antes_dos_dois_pontos(self):
        self.assertEqual(
            logs.tipo_erro("Falha de conexão: tempo esgotado no terminal 3"),
            "Falha de conexão",
        )

    def test_mensagem_sem_tipo_reconhecivel_vira_outros(self):
        for mensagem in (
            "erro sem dois pontos",
            ": começa com dois pontos",
            "Falha 42: tipo com número",
            "<script>alert(1)</script>: tipo com marcação",
        ):
            with self.subTest(mensagem=mensagem):
                self.assertEqual(logs.tipo_erro(mensagem), logs.TIPO_OUTROS)

    def test_tipo_com_espaco_duplo_ou_longo_demais_vira_outros(self):
        longo = "a" * (logs.TAMANHO_MAXIMO_TIPO + 1)
        for mensagem in ("Falha  dupla: x", " Falha: x", "Falha : x", f"{longo}: x"):
            with self.subTest(mensagem=mensagem):
                self.assertEqual(logs.tipo_erro(mensagem), logs.TIPO_OUTROS)

    def test_tipo_no_tamanho_maximo_e_aceito(self):
        tipo = "a" * logs.TAMANHO_MAXIMO_TIPO
        self.assertEqual(logs.tipo_erro(f"{tipo}: x"), tipo)
        self.assertEqual(logs.tipo_erro("a: x"), "a")


class TesteRegexHostil(unittest.TestCase):
    """Entradas feitas para forçar retrocesso no regex terminam rápido."""

    LIMITE_SEGUNDOS = 0.1
    HOSTIS = (
        "a " * 1_000_000,
        "a" * 2_000_000,
        "Falha " * 300_000 + "\x01",
        "2026-12-01 06:00:00 ERROR " + "a " * 1_000_000 + "\x01",
    )

    def medir(self, funcao, texto: str) -> float:
        inicio = time.perf_counter()
        funcao(texto)
        return time.perf_counter() - inicio

    def test_tipo_erro_com_texto_hostil_e_rapido(self):
        for indice, texto in enumerate(self.HOSTIS):
            with self.subTest(caso=indice):
                self.assertLess(self.medir(logs.tipo_erro, texto), self.LIMITE_SEGUNDOS)

    def test_regex_da_linha_com_texto_hostil_e_rapido(self):
        for indice, texto in enumerate(self.HOSTIS):
            with self.subTest(caso=indice):
                duracao = self.medir(logs.LINHA.fullmatch, texto)
                self.assertLess(duracao, self.LIMITE_SEGUNDOS)

    def test_interpretar_linha_longa_e_hostil_e_rapido(self):
        for indice, texto in enumerate(self.HOSTIS):
            with self.subTest(caso=indice):
                duracao = self.medir(logs.interpretar_linha, texto)
                self.assertLess(duracao, self.LIMITE_SEGUNDOS)


LINHAS_VALIDAS = (
    "2026-12-01 06:05:00 INFO Entrega registrada na doca 1",
    "2026-12-01 06:40:10 ERROR Falha na balança: sem resposta da balança 2",
    "2026-12-01 07:01:00 WARNING Fila acima do normal na doca 3",
    "2026-12-01 07:15:00 ERROR Falha na balança: sem resposta da balança 4",
    "2026-12-01 07:59:59 ERROR Falha de conexão: tempo esgotado no terminal 1",
    "2026-12-01 09:00:00 ERROR erro sem tipo",
)


class TesteAnalisarLog(unittest.TestCase):
    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.caminho = Path(temporaria.name) / "operacoes.log"

    def analisar(self, conteudo: bytes | str) -> dict:
        if isinstance(conteudo, str):
            conteudo = conteudo.encode("utf-8")
        self.caminho.write_bytes(conteudo)
        return logs.analisar_log(self.caminho)

    def test_linhas_validas_viram_contagens(self):
        resumo = self.analisar("\n".join(LINHAS_VALIDAS) + "\n")
        self.assertEqual(
            resumo,
            {
                "linhas": 6,
                "por_nivel": {"INFO": 1, "WARNING": 1, "ERROR": 4},
                "erros_por_tipo": {
                    "Falha na balança": 2,
                    "Falha de conexão": 1,
                    "outros": 1,
                },
                "erros_por_hora": {"06": 1, "07": 2, "09": 1},
                "fora_do_padrao": 0,
                "amostras_fora_do_padrao": [],
                "falha": None,
            },
        )

    def test_nivel_sem_ocorrencia_aparece_com_zero(self):
        resumo = self.analisar(LINHAS_VALIDAS[0] + "\n")
        self.assertEqual(resumo["por_nivel"], {"INFO": 1, "WARNING": 0, "ERROR": 0})
        self.assertEqual(resumo["erros_por_tipo"], {})

    def test_erros_por_hora_saem_em_ordem_de_hora(self):
        resumo = self.analisar(
            "2026-12-01 21:00:00 ERROR Falha na impressão: impressora 1 sem papel\n"
            "2026-12-01 08:00:00 ERROR Falha na impressão: impressora 2 sem papel\n"
        )
        self.assertEqual(list(resumo["erros_por_hora"]), ["08", "21"])

    def test_linhas_fora_do_padrao_sao_contadas_e_a_analise_continua(self):
        conteudo = "\n".join(
            [LINHAS_VALIDAS[0], "texto solto", LINHAS_VALIDAS[1], "\x1b[31mcor"]
        )
        with self.assertLogs("ops_report.logs", "WARNING"):
            resumo = self.analisar(conteudo + "\n")
        self.assertEqual(resumo["linhas"], 4)
        self.assertEqual(resumo["fora_do_padrao"], 2)
        self.assertEqual(resumo["por_nivel"]["ERROR"], 1)
        self.assertEqual(
            resumo["amostras_fora_do_padrao"],
            [
                {"linha": 2, "texto": "'texto solto'"},
                {"linha": 4, "texto": r"'\x1b[31mcor'"},
            ],
        )

    def test_amostras_sao_limitadas_em_quantidade_e_tamanho(self):
        with self.assertLogs("ops_report.logs", "WARNING"):
            resumo = self.analisar("y" * 2000 + "\n" + "lixo\n" * 20)
        self.assertEqual(resumo["fora_do_padrao"], 21)
        amostras = resumo["amostras_fora_do_padrao"]
        self.assertEqual(len(amostras), logs.MAX_AMOSTRAS)
        self.assertEqual(amostras[0]["texto"], repr("y" * logs.TAMANHO_AMOSTRA))

    def test_linha_de_um_milhao_de_caracteres_nao_e_carregada_inteira(self):
        conteudo = "x" * 1_000_000 + "\n" + LINHAS_VALIDAS[0] + "\n"
        self.caminho.write_text(conteudo, encoding="utf-8")
        tracemalloc.start()
        try:
            with self.assertLogs("ops_report.logs", "WARNING"):
                resumo = logs.analisar_log(self.caminho)
            _, pico = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(pico, 200_000)
        self.assertEqual((resumo["linhas"], resumo["fora_do_padrao"]), (2, 1))
        self.assertEqual(resumo["por_nivel"]["INFO"], 1)
        amostra = resumo["amostras_fora_do_padrao"][0]
        self.assertEqual(amostra["linha"], 1)
        self.assertLessEqual(len(amostra["texto"]), logs.TAMANHO_AMOSTRA + 2)

    def test_linha_longa_sem_quebra_no_fim_do_arquivo_conta_uma_vez(self):
        with self.assertLogs("ops_report.logs", "WARNING"):
            resumo = self.analisar(LINHAS_VALIDAS[0] + "\n" + "y" * 5000)
        self.assertEqual((resumo["linhas"], resumo["fora_do_padrao"]), (2, 1))

    def test_linha_no_limite_exato_ainda_e_interpretada(self):
        prefixo = "2026-12-01 06:00:00 INFO "
        linha = prefixo + "m" * (logs.TAMANHO_MAXIMO_LINHA - len(prefixo))
        resumo = self.analisar(linha + "\n" + linha)
        self.assertEqual((resumo["linhas"], resumo["fora_do_padrao"]), (2, 0))

    def test_amostra_guarda_o_repr_sem_caractere_de_controle(self):
        with self.assertLogs("ops_report.logs", "WARNING"):
            resumo = self.analisar("\x1b]0;titulo\x07 \x00 \u202e fim\n")
        texto = resumo["amostras_fora_do_padrao"][0]["texto"]
        self.assertEqual(texto, repr("\x1b]0;titulo\x07 \x00 \u202e fim"))
        self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) < 160 for c in texto))

    def test_linhas_em_branco_nao_contam(self):
        resumo = self.analisar("\n" + LINHAS_VALIDAS[0] + "\n\n")
        self.assertEqual((resumo["linhas"], resumo["fora_do_padrao"]), (1, 0))

    def test_quebra_de_linha_do_windows_e_aceita(self):
        resumo = self.analisar(LINHAS_VALIDAS[0] + "\r\n")
        self.assertEqual(resumo["fora_do_padrao"], 0)

    def test_byte_invalido_em_utf8_fica_so_naquela_linha(self):
        resumo = self.analisar(
            b"2026-12-01 06:00:00 INFO doca \xff\n" + LINHAS_VALIDAS[0].encode() + b"\n"
        )
        self.assertEqual(resumo["linhas"], 2)
        self.assertEqual(resumo["por_nivel"]["INFO"], 2)

    def test_arquivo_vazio_devolve_resumo_zerado(self):
        resumo = self.analisar("")
        self.assertEqual(resumo["linhas"], 0)
        self.assertEqual(resumo["por_nivel"], {"INFO": 0, "WARNING": 0, "ERROR": 0})
        self.assertIsNone(resumo["falha"])

    def test_arquivo_inexistente_vira_falha_tecnica(self):
        with self.assertLogs("ops_report.logs", "ERROR") as registro:
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(resumo["falha"], "arquivo de log não encontrado")
        self.assertEqual(resumo["linhas"], 0)
        self.assertIn("não encontrado", registro.output[0])

    def test_pasta_no_lugar_do_arquivo_vira_falha_tecnica(self):
        self.caminho.mkdir()
        with self.assertLogs("ops_report.logs", "ERROR"):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(resumo["falha"], "log não é um arquivo comum")

    def test_arquivo_acima_do_limite_nem_e_lido(self):
        self.caminho.write_bytes(b"x" * (logs.MAX_BYTES_LOG + 1))
        with self.assertLogs("ops_report.logs", "ERROR"):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(
            resumo["falha"],
            f"log com {logs.MAX_BYTES_LOG + 1} bytes, acima de {logs.MAX_BYTES_LOG}",
        )
        self.assertEqual(resumo["linhas"], 0)

    def test_linhas_fora_do_padrao_geram_aviso_com_a_contagem(self):
        self.caminho.write_text("lixo\n", encoding="utf-8")
        with self.assertLogs("ops_report.logs", "WARNING") as registro:
            logs.analisar_log(self.caminho)
        self.assertEqual(
            registro.output,
            ["WARNING:ops_report.logs:log com 1 linha(s) fora do padrão"],
        )

    def test_fifo_vira_falha_sem_bloquear(self):
        os.mkfifo(self.caminho)
        with limite_de_tempo(5), self.assertLogs("ops_report.logs", "ERROR"):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(resumo["falha"], "log não é um arquivo comum")

    def test_dispositivo_vira_falha_sem_ler(self):
        with limite_de_tempo(5), self.assertLogs("ops_report.logs", "ERROR"):
            resumo = logs.analisar_log(Path("/dev/zero"))
        self.assertEqual(resumo["falha"], "log não é um arquivo comum")

    def test_fifo_trocada_depois_do_stat_e_recusada_sem_bloquear(self):
        # Simula a troca entre a conferência e a abertura: o stat diz arquivo
        # comum, mas o que se abre é uma FIFO sem ninguém escrevendo.
        os.mkfifo(self.caminho)
        falso = stat_falso(self.caminho, 10)
        with (
            mock.patch.object(arquivos.os, "stat", return_value=falso),
            limite_de_tempo(5),
            self.assertLogs("ops_report.logs", "ERROR"),
        ):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(resumo["falha"], "log não é um arquivo comum")

    def test_arquivo_maior_que_o_stat_dizia_e_recusado_no_fstat(self):
        self.caminho.write_bytes(b"x" * (logs.MAX_BYTES_LOG + 1))
        falso = stat_falso(self.caminho, 10)
        with (
            mock.patch.object(arquivos.os, "stat", return_value=falso),
            self.assertLogs("ops_report.logs", "ERROR"),
        ):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(
            resumo["falha"],
            f"log com {logs.MAX_BYTES_LOG + 1} bytes, acima de {logs.MAX_BYTES_LOG}",
        )

    def test_leitura_para_no_teto_mesmo_se_stat_e_fstat_enganarem(self):
        linha = b"2026-12-01 06:00:00 INFO ok\n"
        self.caminho.write_bytes(linha * (logs.MAX_BYTES_LOG // len(linha) + 10))
        falso = stat_falso(self.caminho, 10)
        with (
            mock.patch.object(arquivos.os, "stat", return_value=falso),
            mock.patch.object(arquivos.os, "fstat", return_value=falso),
            self.assertLogs("ops_report.logs", "ERROR"),
        ):
            resumo = logs.analisar_log(self.caminho)
        self.assertEqual(
            resumo["falha"],
            f"log passou de {logs.MAX_BYTES_LOG} bytes durante a leitura",
        )
        self.assertEqual(resumo["linhas"], 0)

    def test_poucos_tipos_aparecem_todos_e_sem_tipo_vira_outros(self):
        resumo = self.analisar("\n".join(LINHAS_VALIDAS))
        self.assertEqual(
            resumo["erros_por_tipo"],
            {"Falha na balança": 2, "Falha de conexão": 1, "outros": 1},
        )

    def test_log_do_gerador_nao_tem_linha_fora_do_padrao(self):
        linhas = generator.criar_log(random.Random(generator.SEED), 300)
        resumo = self.analisar("\n".join(linhas) + "\n")
        self.assertEqual(resumo["linhas"], 300)
        self.assertEqual(resumo["fora_do_padrao"], 0)
        self.assertEqual(sum(resumo["por_nivel"].values()), 300)
        self.assertEqual(
            set(resumo["erros_por_tipo"]),
            {"Falha na balança", "Falha de conexão", "Falha na impressão"},
        )


class TesteTetoDeTipos(unittest.TestCase):
    """Log hostil com milhares de tipos distintos não gera resumo sem fim."""

    def setUp(self):
        temporaria = tempfile.TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        self.caminho = Path(temporaria.name) / "operacoes.log"

    def test_log_no_tamanho_maximo_com_tipos_distintos_tem_resumo_limitado(self):
        erros = escrever_log_de_tipos_distintos(self.caminho, logs.MAX_BYTES_LOG)
        self.assertEqual(self.caminho.stat().st_size, logs.MAX_BYTES_LOG)
        resumo = logs.analisar_log(self.caminho)
        self.assertIsNone(resumo["falha"])
        self.assertLessEqual(len(resumo["erros_por_tipo"]), logs.MAX_TIPOS_ERRO + 1)
        self.assertEqual(sum(resumo["erros_por_tipo"].values()), erros)
        self.assertEqual(resumo["por_nivel"]["ERROR"], erros)

    def test_restante_dos_tipos_soma_em_outros(self):
        linhas = [
            f"2026-12-01 06:00:00 ERROR Tipo {letra}: x"
            for indice, letra in enumerate("abcdefghijklmnopqrstuvwxy")
            for _ in range(indice + 1)
        ]
        self.caminho.write_text("\n".join(linhas), encoding="utf-8")
        tipos = logs.analisar_log(self.caminho)["erros_por_tipo"]
        self.assertEqual(logs.MAX_TIPOS_ERRO, 20)
        self.assertEqual(len(tipos), 21)
        self.assertEqual(tipos["Tipo y"], 25)
        self.assertNotIn("Tipo e", tipos)
        self.assertEqual(tipos["outros"], 1 + 2 + 3 + 4 + 5)

    def test_tipo_novo_depois_do_teto_de_distintos_conta_em_outros(self):
        # Prova o teto durante a leitura: "Tardio" é o mais frequente, mas chega
        # depois de MAX_TIPOS_DISTINTOS tipos e não ganha contador próprio.
        erros = escrever_log_de_tipos_distintos(self.caminho, 60_000)
        self.assertGreater(erros, logs.MAX_TIPOS_DISTINTOS)
        with self.caminho.open("a", encoding="utf-8") as arquivo:
            arquivo.write("2026-12-01 06:00:00 ERROR Tardio: x\n" * 50)
        tipos = logs.analisar_log(self.caminho)["erros_por_tipo"]
        self.assertNotIn("Tardio", tipos)
        self.assertGreaterEqual(tipos["outros"], 50)


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from scripts import contraste

TOKENS_BONS = """
:root {
  color-scheme: light dark;
  --claro: #FFFFFF;
  --escuro: #000000;
  --azul: #0E6F86;
  --cor-fundo: light-dark(var(--claro), var(--escuro));
  --cor-texto: light-dark(var(--escuro), var(--claro));
  --botao-texto: var(--cor-texto);
}
:root[data-tema="claro"] { color-scheme: light; }
:root[data-tema="escuro"] { color-scheme: dark; }
body { color: var(--cor-texto); background: var(--cor-fundo); }
.botao { color: var(--botao-texto); }
"""


class TestRazao(unittest.TestCase):
    def test_razao_de_contraste_da_wcag(self):
        self.assertAlmostEqual(contraste.razao("#FFFFFF", "#000000"), 21.0, places=2)
        self.assertAlmostEqual(contraste.razao("#777777", "#777777"), 1.0, places=2)
        self.assertAlmostEqual(contraste.razao("#0E6F86", "#F7F5EF"), 5.3, places=1)

    def test_matiz(self):
        self.assertAlmostEqual(contraste.matiz("#FF0000"), 0.0)
        self.assertAlmostEqual(contraste.matiz("#00FF00"), 120.0)
        self.assertAlmostEqual(contraste.matiz("#0E6F86"), 191.5, places=0)


class TestTemas(unittest.TestCase):
    def test_le_os_dois_temas_pelo_light_dark(self):
        temas = contraste.temas(TOKENS_BONS)
        self.assertEqual(temas["claro"]["cor-fundo"], "#FFFFFF")
        self.assertEqual(temas["escuro"]["cor-fundo"], "#000000")
        self.assertEqual(temas["escuro"]["cor-texto"], "#FFFFFF")

    def test_primitivo_inexistente_e_erro(self):
        with self.assertRaises(contraste.TokensInvalidos):
            contraste.temas(
                ":root { --cor-x: light-dark(var(--nada), var(--nada)); }\n"
            )


class TestPainel(unittest.TestCase):
    def test_todos_os_pares_do_painel_passam_nos_tres_caminhos(self):
        resultados = contraste.conferir(contraste.ler_css(contraste.CSS_PAINEL))
        reprovados = [r for r in resultados if not r.passou]
        self.assertEqual(reprovados, [])
        por_caminho = {}
        for r in resultados:
            chave = (r.caminho, r.tema)
            por_caminho.setdefault(chave, set()).add((r.frente, r.fundo))
        todos = {(frente, fundo) for frente, fundo, _, _ in contraste.PARES}
        self.assertEqual(
            por_caminho,
            {
                ("sistema", "claro"): todos,
                ("sistema", "escuro"): todos,
                ("claro", "claro"): todos,
                ("escuro", "escuro"): todos,
            },
        )

    def test_os_quatro_selos_de_status_entram_na_conferencia(self):
        resultados = contraste.conferir(contraste.ler_css(contraste.CSS_PAINEL))
        frentes = {r.frente for r in resultados}
        for estado in ("sucesso", "neutro", "alerta", "erro"):
            self.assertIn(f"cor-{estado}-texto", frentes)

    def test_pares_da_linha_em_foco_do_filtro_atual_da_borda_e_da_barra(self):
        pares = {
            (frente, fundo): minimo for frente, fundo, minimo, _ in contraste.PARES
        }
        esperados = {
            ("cor-texto", "cor-linha-hover"): contraste.TEXTO,
            ("cor-texto-secundario", "cor-linha-hover"): contraste.TEXTO,
            ("cor-foco", "cor-linha-hover"): contraste.NAO_TEXTO,
            ("cor-fundo", "cor-texto"): contraste.TEXTO,
            ("cor-borda", "cor-fundo"): contraste.NAO_TEXTO,
            ("cor-borda", "cor-linha-hover"): contraste.NAO_TEXTO,
            ("cor-texto-secundario", "cor-fundo"): contraste.TEXTO,
            ("cor-ocre", "cor-fundo"): contraste.NAO_TEXTO,
            ("cor-ocre", "cor-linha-hover"): contraste.NAO_TEXTO,
            **{
                (f"cor-{estado}-texto", fundo): contraste.NAO_TEXTO
                for estado in contraste.ESTADOS
                for fundo in ("cor-fundo", "cor-linha-hover")
            },
        }
        for par, minimo in esperados.items():
            with self.subTest(par=par):
                self.assertIn(par, pares)
                self.assertGreaterEqual(pares[par], minimo)

    def test_css_do_painel_respeita_os_niveis_de_token(self):
        css = contraste.ler_css(contraste.CSS_PAINEL)
        self.assertEqual(contraste.violacoes_de_tokens(css), [])

    def test_acento_nao_usa_cor_de_estado(self):
        temas = contraste.temas(contraste.ler_css(contraste.CSS_PAINEL))
        for nome, cores in temas.items():
            with self.subTest(tema=nome):
                self.assertTrue(contraste.acento_permitido(cores["cor-acento"]))


class TestRegrasFalham(unittest.TestCase):
    def test_caminho_de_tema_ausente_trocado_ou_com_token_e_erro(self):
        claro = ':root[data-tema="claro"] { color-scheme: light; }'
        self.assertIn(claro, TOKENS_BONS)
        for css in (
            TOKENS_BONS.replace(claro, ""),
            TOKENS_BONS.replace(claro, claro.replace("light", "dark")),
            TOKENS_BONS.replace(claro, claro.replace(";", "; --claro: #777777;")),
            TOKENS_BONS.replace("color-scheme: light dark;", ""),
        ):
            with self.subTest(css=css):
                with self.assertRaises(contraste.TokensInvalidos):
                    contraste.conferir(css, ())

    def test_par_abaixo_do_minimo_reprova(self):
        css = TOKENS_BONS.replace("--escuro: #000000", "--escuro: #EEEEEE")
        pares = (("cor-texto", "cor-fundo", 4.5, "texto"),)
        resultados = contraste.conferir(css, pares)
        self.assertTrue(any(not r.passou for r in resultados))

    def test_minimo_de_3_para_foco(self):
        css = TOKENS_BONS.replace("--escuro: #000000", "--escuro: #949494")
        pares = (("cor-texto", "cor-fundo", 3.0, "foco"),)
        self.assertTrue(all(r.passou for r in contraste.conferir(css, pares)))
        pares = (("cor-texto", "cor-fundo", 4.5, "texto"),)
        self.assertFalse(all(r.passou for r in contraste.conferir(css, pares)))

    def test_acento_verde_ambar_ou_vermelho_e_recusado(self):
        for cor in ("#1E8A3A", "#D99A00", "#C0392B", "#E0301E"):
            with self.subTest(cor=cor):
                self.assertFalse(contraste.acento_permitido(cor))
        self.assertTrue(contraste.acento_permitido("#0E6F86"))

    def test_regra_com_cor_literal_ou_primitivo_e_acusada(self):
        for regra, achado in (
            ("p { color: #FF0000; }", "cor literal"),
            ("p { color: var(--claro); }", "primitivo fora dos tokens"),
            ("p { color: rgb(0 0 0); }", "cor literal"),
        ):
            with self.subTest(regra=regra):
                achados = contraste.violacoes_de_tokens(TOKENS_BONS + regra)
                self.assertTrue(any(achado in a for a in achados), achados)

    def test_token_de_componente_que_usa_primitivo_e_acusado(self):
        css = TOKENS_BONS.replace(
            "--botao-texto: var(--cor-texto)", "--botao-texto: var(--escuro)"
        )
        achados = contraste.violacoes_de_tokens(css)
        self.assertTrue(any("componente" in a for a in achados), achados)

    def test_main_sai_com_0_no_painel_e_1_quando_algum_par_reprova(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(contraste.main([]), 0)
        css = contraste.ler_css(contraste.CSS_PAINEL).replace(
            "--grafite-600: #5E584D", "--grafite-600: #B0B0A8"
        )
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "painel.css"
            caminho.write_text(css, encoding="utf-8")
            saida = io.StringIO()
            with contextlib.redirect_stdout(saida):
                self.assertEqual(contraste.main([str(caminho)]), 1)
        self.assertIn("cor-texto-secundario", saida.getvalue())


if __name__ == "__main__":
    unittest.main()

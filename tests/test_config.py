import os
import secrets
import string
import tempfile
import unittest
from pathlib import Path

from ops_report.config import (
    API_URL_PADRAO,
    BANCO_PADRAO,
    MAX_BYTES_ENV,
    MAX_DESTINATARIOS,
    ConfigAPI,
    ConfigClienteAPI,
    ConfigInvalida,
    LimitesHealth,
    carregar_api,
    carregar_cliente_api,
    carregar_health,
    carregar_smtp,
    ler_env,
)

SENHA = "s3nh4-que-nao-pode-vazar"
VALIDO_LOCAL = (
    "SMTP_HOST=localhost\n"
    "SMTP_PORTA=1025\n"
    "SMTP_REMETENTE=ops@exemplo.test\n"
    "SMTP_DESTINATARIOS=ana@exemplo.test, bia@exemplo.test\n"
)
VALIDO_REMOTO = (
    "SMTP_HOST=smtp.exemplo.test\n"
    "SMTP_PORTA=587\n"
    "SMTP_REMETENTE=ops@exemplo.test\n"
    "SMTP_DESTINATARIOS=ana@exemplo.test\n"
    "SMTP_USUARIO=ops@exemplo.test\n"
    f"SMTP_SENHA={SENHA}\n"
)


class BaseEnv(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = self.pasta / ".env"

    def gravar(self, texto: str | bytes, modo: int = 0o600) -> Path:
        dados = texto.encode() if isinstance(texto, str) else texto
        self.env.write_bytes(dados)
        os.chmod(self.env, modo)
        return self.env

    def falha(self, texto: str, modo: int = 0o600) -> str:
        self.gravar(texto, modo)
        with self.assertRaises(ConfigInvalida) as contexto:
            carregar_smtp(self.env)
        return str(contexto.exception)


class TestLerEnv(BaseEnv):
    def test_le_pares_e_ignora_comentarios_e_linhas_vazias(self):
        self.gravar('# comentário\n\nA=1\nB_2 = dois \nC="com aspas"\n')
        self.assertEqual(ler_env(self.env), {"A": "1", "B_2": "dois", "C": "com aspas"})

    def test_permissao_0644_e_recusada_sem_mostrar_valores(self):
        self.gravar(VALIDO_REMOTO, 0o644)
        with self.assertRaises(ConfigInvalida) as contexto:
            ler_env(self.env)
        mensagem = str(contexto.exception)
        self.assertIn("0644", mensagem)
        self.assertNotIn(SENHA, mensagem)

    def test_qualquer_permissao_de_grupo_ou_outros_e_recusada(self):
        for modo in (0o640, 0o604, 0o620, 0o602, 0o700 | 0o001):
            with self.subTest(modo=oct(modo)):
                self.gravar("A=1\n", modo)
                with self.assertRaises(ConfigInvalida):
                    ler_env(self.env)

    def test_0400_e_aceita(self):
        self.gravar("A=1\n", 0o400)
        self.assertEqual(ler_env(self.env), {"A": "1"})

    def test_ausente_e_recusado(self):
        with self.assertRaises(ConfigInvalida):
            ler_env(self.pasta / "nao-existe")

    def test_diretorio_e_recusado(self):
        with self.assertRaises(ConfigInvalida):
            ler_env(self.pasta)

    def test_fifo_e_recusada_sem_travar(self):
        fifo = self.pasta / "fifo"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(ConfigInvalida):
            ler_env(fifo)

    def test_acima_do_limite_e_recusado(self):
        self.gravar("A=" + "x" * MAX_BYTES_ENV + "\n")
        with self.assertRaises(ConfigInvalida):
            ler_env(self.env)

    def test_linha_fora_do_formato_cita_so_o_numero(self):
        self.gravar(f"A=1\n{SENHA}\n")
        with self.assertRaises(ConfigInvalida) as contexto:
            ler_env(self.env)
        self.assertIn("linha 2", str(contexto.exception))
        self.assertNotIn(SENHA, str(contexto.exception))

    def test_nome_repetido_e_recusado(self):
        self.gravar("A=1\nA=2\n")
        with self.assertRaises(ConfigInvalida):
            ler_env(self.env)

    def test_utf8_invalido_e_recusado_sem_mostrar_conteudo(self):
        self.gravar(b"A=\xff\xfe\n")
        with self.assertRaises(ConfigInvalida) as contexto:
            ler_env(self.env)
        self.assertNotIn("\\xff", str(contexto.exception))


class TestCarregarSmtp(BaseEnv):
    def test_local_sem_tls_e_sem_credencial(self):
        config = carregar_smtp(self.gravar(VALIDO_LOCAL))
        self.assertEqual(config.host, "localhost")
        self.assertEqual(config.porta, 1025)
        self.assertEqual(config.remetente, "ops@exemplo.test")
        self.assertEqual(config.destinatarios, ("ana@exemplo.test", "bia@exemplo.test"))
        self.assertFalse(config.tls)
        self.assertIsNone(config.usuario)

    def test_remoto_exige_tls(self):
        config = carregar_smtp(self.gravar(VALIDO_REMOTO))
        self.assertTrue(config.tls)
        self.assertEqual(config.senha, SENHA)

    def test_loopback_por_ip_nao_usa_tls(self):
        config = carregar_smtp(
            self.gravar(VALIDO_LOCAL.replace("localhost", "127.0.0.1"))
        )
        self.assertFalse(config.tls)

    def test_senha_fora_do_repr(self):
        config = carregar_smtp(self.gravar(VALIDO_REMOTO))
        self.assertNotIn(SENHA, repr(config))

    def test_env_incompleto_lista_os_nomes_sem_valores(self):
        mensagem = self.falha(
            "SMTP_HOST=smtp.exemplo.test\nSMTP_USUARIO=u@exemplo.test\n"
            f"SMTP_SENHA={SENHA}\n"
        )
        for nome in ("SMTP_PORTA", "SMTP_REMETENTE", "SMTP_DESTINATARIOS"):
            self.assertIn(nome, mensagem)
        self.assertNotIn("smtp.exemplo.test", mensagem)
        self.assertNotIn(SENHA, mensagem)

    def test_variavel_vazia_conta_como_ausente(self):
        mensagem = self.falha(VALIDO_LOCAL.replace("SMTP_PORTA=1025", "SMTP_PORTA="))
        self.assertIn("SMTP_PORTA", mensagem)

    def test_valores_invalidos_citam_so_o_nome(self):
        casos = {
            "SMTP_HOST": ("localhost", "local host;rm"),
            "SMTP_PORTA": ("1025", "70000"),
            "SMTP_REMETENTE": ("ops@exemplo.test", "ops@exemplo.test>x"),
        }
        for nome, (antigo, novo) in casos.items():
            with self.subTest(nome=nome):
                mensagem = self.falha(VALIDO_LOCAL.replace(antigo, novo, 1))
                self.assertIn(nome, mensagem)
                self.assertNotIn(novo, mensagem)

    def test_porta_zero_e_recusada(self):
        self.assertIn("SMTP_PORTA", self.falha(VALIDO_LOCAL.replace("1025", "0")))

    def test_destinatario_com_cabecalho_injetado_e_recusado(self):
        for valor in (
            "ana@exemplo.test\rBcc: x@y.test",
            "ana@exemplo.test Bcc: x@y.test",
            "Ana <ana@exemplo.test>",
            "ana@exemplo.test,,bia@exemplo.test",
            "ana@exemplo.test;bia@exemplo.test",
        ):
            with self.subTest(valor=valor):
                texto = VALIDO_LOCAL.replace(
                    "ana@exemplo.test, bia@exemplo.test", valor
                )
                self.gravar(texto)
                with self.assertRaises(ConfigInvalida) as contexto:
                    carregar_smtp(self.env)
                self.assertNotIn("x@y.test", str(contexto.exception))

    def test_destinatarios_acima_do_maximo(self):
        lista = ",".join(f"p{n}@exemplo.test" for n in range(MAX_DESTINATARIOS + 1))
        texto = VALIDO_LOCAL.replace("ana@exemplo.test, bia@exemplo.test", lista)
        self.assertIn("SMTP_DESTINATARIOS", self.falha(texto))

    def test_destinatarios_no_maximo_e_repetidos_colapsam(self):
        lista = ",".join(f"p{n}@exemplo.test" for n in range(MAX_DESTINATARIOS))
        texto = VALIDO_LOCAL.replace(
            "ana@exemplo.test, bia@exemplo.test", lista + ",p0@exemplo.test"
        )
        config = carregar_smtp(self.gravar(texto))
        self.assertEqual(len(config.destinatarios), MAX_DESTINATARIOS)

    def test_usuario_sem_senha_e_recusado(self):
        texto = VALIDO_REMOTO.replace(f"SMTP_SENHA={SENHA}\n", "")
        self.assertIn("SMTP_SENHA", self.falha(texto))

    def test_usuario_e_senha_fora_do_ascii_sao_recusados_sem_repetir_o_valor(self):
        # O smtplib codifica a credencial em ASCII: sem esta recusa, o envio
        # levantaria UnicodeEncodeError com o caractere da senha na mensagem.
        for nome, valor in (
            ("SMTP_SENHA", "senh\u00e1-secreta"),
            ("SMTP_SENHA", "senha\u00a0secreta"),
            ("SMTP_USUARIO", "op\u00e9@exemplo.test"),
        ):
            with self.subTest(nome=nome, valor=ascii(valor)):
                atual = SENHA if nome == "SMTP_SENHA" else "ops@exemplo.test"
                texto = VALIDO_REMOTO.replace(f"{nome}={atual}", f"{nome}={valor}")
                mensagem = self.falha(texto)
                self.assertIn(nome, mensagem)
                self.assertNotIn(valor, mensagem)

    def test_credencial_sem_tls_e_recusada(self):
        texto = VALIDO_REMOTO.replace("smtp.exemplo.test", "localhost")
        mensagem = self.falha(texto)
        self.assertIn("TLS", mensagem)
        self.assertNotIn(SENHA, mensagem)

    def test_permissao_aberta_e_conferida_antes_de_tudo(self):
        mensagem = self.falha(VALIDO_REMOTO, 0o644)
        self.assertIn("0644", mensagem)
        self.assertNotIn(SENHA, mensagem)


class TestCarregarHealth(BaseEnv):
    def falha_health(self, texto: str) -> str:
        self.gravar(texto)
        with self.assertRaises(ConfigInvalida) as contexto:
            carregar_health(self.env)
        return str(contexto.exception)

    def test_sem_variaveis_usa_os_limites_padrao(self):
        self.gravar(VALIDO_LOCAL)
        self.assertEqual(
            carregar_health(self.env),
            LimitesHealth(cpu_max=80.0, memoria_max=90.0, disco_livre_min=20.0),
        )

    def test_le_os_limites_do_env(self):
        self.gravar(
            "HEALTH_CPU_MAX=75.5\nHEALTH_MEMORIA_MAX=85\nHEALTH_DISCO_LIVRE_MIN=10\n"
        )
        self.assertEqual(
            carregar_health(self.env),
            LimitesHealth(cpu_max=75.5, memoria_max=85.0, disco_livre_min=10.0),
        )

    def test_extremos_0_e_100_sao_aceitos(self):
        self.gravar("HEALTH_CPU_MAX=0\nHEALTH_DISCO_LIVRE_MIN=100\n")
        limites = carregar_health(self.env)
        self.assertEqual((limites.cpu_max, limites.disco_livre_min), (0.0, 100.0))

    def test_valores_invalidos_sao_recusados_citando_so_o_nome(self):
        invalidos = (
            "abc",
            "-5",
            "nan",
            "NaN",
            "inf",
            "-inf",
            "100.1",
            "101",
            "1e2",
            "0x10",
            "50%",
            " ",
            "5,5",
            "１２",
            "٥",
        )
        for nome in ("HEALTH_CPU_MAX", "HEALTH_MEMORIA_MAX", "HEALTH_DISCO_LIVRE_MIN"):
            for valor in invalidos:
                with self.subTest(nome=nome, valor=valor):
                    mensagem = self.falha_health(f"{nome}={valor}\n")
                    self.assertIn(nome, mensagem)
                    self.assertNotIn(valor.strip() or "§", mensagem)

    def test_vazio_e_recusado_em_vez_de_virar_padrao(self):
        self.assertIn("HEALTH_CPU_MAX", self.falha_health("HEALTH_CPU_MAX=\n"))

    def test_valor_longo_e_recusado(self):
        self.assertIn("HEALTH_CPU_MAX", self.falha_health("HEALTH_CPU_MAX=" + "1" * 50))

    def test_permissao_aberta_e_recusada(self):
        self.gravar("HEALTH_CPU_MAX=80\n", 0o644)
        with self.assertRaises(ConfigInvalida):
            carregar_health(self.env)


# 43 caracteres no formato do token, mas só 11 distintos: passa no ConfigAPI
# dos testes e é recusado por carregar_api, então copiá-lo para o .env não
# sobe a API. Token aceito do .env nos testes é sempre sorteado na hora.
TOKEN = "Abc_123-" * 5 + "xyz"


class TestCarregarApi(BaseEnv):
    def falha_api(self, texto: str) -> str:
        self.gravar(texto)
        with self.assertRaises(ConfigInvalida) as contexto:
            carregar_api(self.env)
        return str(contexto.exception)

    def test_le_o_token_e_usa_o_banco_padrao(self):
        token = secrets.token_urlsafe(32)
        self.gravar(f"API_TOKEN={token}\n")
        config = carregar_api(self.env)
        self.assertEqual(config.token, token)
        self.assertEqual(config.banco, BANCO_PADRAO)

    def test_token_ausente_ou_vazio_impede_a_partida(self):
        for texto in ("SMTP_HOST=localhost\n", "API_TOKEN=\n"):
            with self.subTest(texto=texto):
                self.assertIn("API_TOKEN", self.falha_api(texto))

    def test_token_curto_longo_ou_com_caractere_fora_do_alfabeto_e_recusado(self):
        for token in (
            TOKEN[:31],
            "a" * 257,
            TOKEN[:20] + " " + TOKEN[21:],
            TOKEN[:-1] + "\u00e9",
            TOKEN[:-1] + ":",
            TOKEN[:-1] + "=",
        ):
            with self.subTest(tamanho=len(token)):
                mensagem = self.falha_api(f"API_TOKEN={token}\n")
                self.assertIn("API_TOKEN inválido", mensagem)
                self.assertNotIn(token, mensagem)

    def test_32_e_256_caracteres_sao_aceitos(self):
        for token in (secrets.token_urlsafe(24), secrets.token_urlsafe(192)):
            with self.subTest(tamanho=len(token)):
                self.gravar(f"API_TOKEN={token}\n")
                self.assertEqual(carregar_api(self.env).token, token)

    def test_config_criada_direto_tambem_valida_o_token(self):
        with self.assertRaises(ConfigInvalida):
            ConfigAPI(token="curto")
        with self.assertRaises(ConfigInvalida):
            ConfigAPI(token=None)

    def test_token_com_poucos_caracteres_distintos_e_recusado(self):
        for token in (TOKEN, "a" * 43, "ab" * 128, string.hexdigits[:15] * 3):
            with self.subTest(token=token[:12]):
                mensagem = self.falha_api(f"API_TOKEN={token}\n")
                self.assertIn("API_TOKEN fraco", mensagem)
                self.assertNotIn(token, mensagem)

    def test_16_caracteres_distintos_e_aceito(self):
        token = string.hexdigits[:16] * 2
        self.gravar(f"API_TOKEN={token}\n")
        self.assertEqual(carregar_api(self.env).token, token)

    def test_env_example_versionado_e_recusado(self):
        """Quem copia o exemplo sem gerar um token não sobe a API."""
        exemplo = Path(__file__).resolve().parent.parent / ".env.example"
        self.assertIn("API_TOKEN", self.falha_api(exemplo.read_text("utf-8")))

    def test_token_nao_aparece_no_repr(self):
        self.assertNotIn(TOKEN, repr(ConfigAPI(token=TOKEN)))


SENHA_PAINEL = "cavalo-correto-bateria-grampo"
SEGREDO_PAINEL = "-".join(("assina", "formulario", "de-envio", "csv-2026", "qxz"))


class TestSenhaDoPainel(BaseEnv):
    def setUp(self):
        super().setUp()
        self.token = secrets.token_urlsafe(32)

    def carregar(self, linha: str) -> ConfigAPI:
        self.gravar(
            f"API_TOKEN={self.token}\nPAINEL_SEGREDO={SEGREDO_PAINEL}\n{linha}\n"
        )
        return carregar_api(self.env)

    def falha(self, linha: str) -> str:
        with self.assertRaises(ConfigInvalida) as contexto:
            self.carregar(linha)
        return str(contexto.exception)

    def test_sem_a_variavel_o_painel_fica_desligado(self):
        for linha in ("", "PAINEL_SENHA="):
            with self.subTest(linha=linha):
                self.assertIsNone(self.carregar(linha).senha_painel)

    def test_le_a_senha_inclusive_com_acento(self):
        for senha in (SENHA_PAINEL, "sen\u00e7a-com-acento-\u00e9-longa"):
            with self.subTest(senha=senha):
                config = self.carregar(f"PAINEL_SENHA={senha}")
                self.assertEqual(config.senha_painel, senha)

    def test_senha_curta_longa_ou_com_controle_e_recusada(self):
        for senha in ("curta", "a" * 15 + "b" * 242, SENHA_PAINEL + "\u202e"):
            with self.subTest(tamanho=len(senha)):
                mensagem = self.falha(f"PAINEL_SENHA={senha}")
                self.assertIn("PAINEL_SENHA inválida", mensagem)
                self.assertNotIn(senha, mensagem)

    def test_senha_fraca_e_recusada_sem_repetir_o_valor(self):
        for senha in (
            "a" * 16,
            "ab" * 10,
            "0123456789abcdefgh",
            "abcdefghijklmnopqrst",
            "zyxwvutsrqponmlkjihg",
            "aabbccddeeffgghhiijj",
            "1111222233334444",
            "qwerty-Plus-Something!",
            "MinhaSenha-do-painel1",
            "Password-Forte-2026",
            "Operador-Xz-9fkq-Lmw",
            "ADMIN-qualquer-coisa-7",
            "Kp-12345-wqzrtyvm",
            "x9-ops-report-Wq7m",
        ):
            with self.subTest(senha=senha):
                mensagem = self.falha(f"PAINEL_SENHA={senha}")
                self.assertIn("PAINEL_SENHA fraca", mensagem)
                self.assertNotIn(senha, mensagem)

    def test_senha_forte_passa(self):
        for senha in (
            SENHA_PAINEL,
            "Tr0vao-Lim\u00e3o-Ciclo-Ponte",
            "mx7-Qk2-zLp9-Wv4-Rt8",
        ):
            with self.subTest(senha=senha):
                self.assertEqual(
                    self.carregar(f"PAINEL_SENHA={senha}").senha_painel, senha
                )

    def test_config_criada_direto_tambem_recusa_senha_fraca(self):
        with self.assertRaises(ConfigInvalida):
            ConfigAPI(token=TOKEN, senha_painel="a" * 20)

    def test_senha_igual_ao_token_e_recusada(self):
        mensagem = self.falha(f"PAINEL_SENHA={self.token}")
        self.assertIn("PAINEL_SENHA", mensagem)
        self.assertNotIn(self.token, mensagem)

    def test_config_criada_direto_tambem_valida(self):
        with self.assertRaises(ConfigInvalida):
            ConfigAPI(token=TOKEN, senha_painel="curta")
        with self.assertRaises(ConfigInvalida):
            ConfigAPI(token=TOKEN, senha_painel=b"bytes-nao-sao-senha-valida")

    def test_senha_nao_aparece_no_repr(self):
        config = ConfigAPI(
            token=TOKEN, senha_painel=SENHA_PAINEL, segredo_painel=SEGREDO_PAINEL
        )
        self.assertNotIn(SENHA_PAINEL, repr(config))
        self.assertNotIn(SEGREDO_PAINEL, repr(config))


class TestSegredoDoPainel(BaseEnv):
    def setUp(self):
        super().setUp()
        self.token = secrets.token_urlsafe(32)

    def carregar(self, linha: str) -> ConfigAPI:
        self.gravar(f"API_TOKEN={self.token}\nPAINEL_SENHA={SENHA_PAINEL}\n{linha}\n")
        return carregar_api(self.env)

    def test_le_o_segredo_gerado_pelo_comando_do_exemplo(self):
        segredo = secrets.token_urlsafe(32)
        config = self.carregar(f"PAINEL_SEGREDO={segredo}")
        self.assertEqual(config.segredo_painel, segredo)

    def test_painel_ligado_sem_segredo_ou_com_segredo_ruim_impede_a_partida(self):
        for linha in (
            "",
            "PAINEL_SEGREDO=",
            "PAINEL_SEGREDO=curto",
            "PAINEL_SEGREDO=" + "ab" * 20,
            "PAINEL_SEGREDO=" + "\u00e9" * 40,
            f"PAINEL_SEGREDO={SEGREDO_PAINEL} x",
            f"PAINEL_SEGREDO={self.token}",
        ):
            with self.subTest(linha=linha):
                with self.assertRaises(ConfigInvalida) as contexto:
                    self.carregar(linha)
                mensagem = str(contexto.exception)
                self.assertIn("PAINEL_SEGREDO", mensagem)
                if valor := linha.partition("=")[2]:
                    self.assertNotIn(valor, mensagem)

    def test_segredo_igual_a_senha_e_recusado(self):
        senha = secrets.token_urlsafe(32)
        with self.assertRaisesRegex(ConfigInvalida, "PAINEL_SEGREDO não pode repetir"):
            ConfigAPI(token=TOKEN, senha_painel=senha, segredo_painel=senha)

    def test_sem_painel_o_segredo_nao_e_exigido(self):
        self.assertIsNone(ConfigAPI(token=TOKEN).segredo_painel)

    def test_origem_vem_da_porta_configurada(self):
        config = ConfigAPI(token=TOKEN, porta=8080)
        self.assertEqual(config.origem, "http://127.0.0.1:8080")


class TestCarregarClienteApi(BaseEnv):
    def setUp(self):
        super().setUp()
        self.token = secrets.token_urlsafe(32)

    def carregar(self, texto: str) -> ConfigClienteAPI | None:
        self.gravar(texto)
        return carregar_cliente_api(self.env)

    def falha_cliente(self, texto: str) -> str:
        self.gravar(texto)
        with self.assertRaises(ConfigInvalida) as contexto:
            carregar_cliente_api(self.env)
        return str(contexto.exception)

    def test_sem_token_o_envio_fica_desligado(self):
        """A CLI roda sem a API: sem API_TOKEN não há envio, e não é erro."""
        for texto in ("SMTP_HOST=localhost\n", "API_TOKEN=\n"):
            with self.subTest(texto=texto):
                self.assertIsNone(self.carregar(texto))

    def test_env_example_versionado_deixa_o_envio_desligado(self):
        exemplo = Path(__file__).resolve().parent.parent / ".env.example"
        self.assertIsNone(self.carregar(exemplo.read_text("utf-8")))

    def test_sem_url_usa_a_api_local(self):
        config = self.carregar(f"API_TOKEN={self.token}\n")
        self.assertEqual(config.url, API_URL_PADRAO)
        self.assertEqual(config.token, self.token)
        self.assertEqual(API_URL_PADRAO, "http://127.0.0.1:5000")

    def test_urls_aceitas(self):
        for url in (
            "http://127.0.0.1:5000",
            "http://localhost:8080/",
            "http://[::1]:5000",
            "https://api.exemplo.test",
            "https://api.exemplo.test:8443",
        ):
            with self.subTest(url=url):
                config = self.carregar(f"API_TOKEN={self.token}\nAPI_URL={url}\n")
                self.assertEqual(config.url, url.rstrip("/"))

    def test_urls_recusadas_citam_so_o_nome(self):
        for url in (
            "file:///etc/passwd",
            "ftp://127.0.0.1/",
            "javascript:alert(1)",
            "http://api.exemplo.test",
            "http://192.168.0.10:5000",
            "http://127.0.0.1.exemplo.test",
            "https://usuario:senha@api.exemplo.test",
            "https://api.exemplo.test/v1",
            "https://api.exemplo.test/?x=1",
            "https://api.exemplo.test/#x",
            "https://api.exemplo.test:0",
            "https://api.exemplo.test:99999",
            "https://api.exemplo.test:porta",
            "https://api_exemplo.test",
            "https://",
            "127.0.0.1:5000",
            "https://api.exemplo.test\u00e9",
            "https://" + "a" * 300 + ".test",
        ):
            with self.subTest(url=url):
                mensagem = self.falha_cliente(
                    f"API_TOKEN={self.token}\nAPI_URL={url}\n"
                )
                self.assertIn("API_URL inválida", mensagem)
                self.assertNotIn(url, mensagem)

    def test_token_presente_mas_fraco_ou_invalido_e_recusado(self):
        for token, motivo in (
            (TOKEN[:31], "API_TOKEN inválido"),
            (TOKEN, "API_TOKEN fraco"),
        ):
            with self.subTest(motivo=motivo):
                mensagem = self.falha_cliente(f"API_TOKEN={token}\n")
                self.assertIn(motivo, mensagem)
                self.assertNotIn(token, mensagem)

    def test_url_sem_token_e_recusada(self):
        mensagem = self.falha_cliente("API_URL=http://127.0.0.1:5000\n")
        self.assertIn("API_URL sem API_TOKEN", mensagem)

    def test_token_nao_aparece_no_repr(self):
        config = ConfigClienteAPI(url=API_URL_PADRAO, token=self.token)
        self.assertNotIn(self.token, repr(config))


if __name__ == "__main__":
    unittest.main()

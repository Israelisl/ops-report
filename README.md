# ops-report

[![CI](https://github.com/Israelisl/ops-report/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Israelisl/ops-report/actions/workflows/ci.yml)

Aplicação prática de automação Python, administração de sistemas e servidor MCP.

É uma ferramenta de linha de comando, executada todo dia, que valida dados sintéticos de entregas, gera um relatório em PDF, envia por e-mail, checa a saúde da máquina e registra cada execução numa API própria. É um projeto de estudo pessoal que aplica o conteúdo do Google IT Automation with Python Professional Certificate e dos cursos de MCP da Anthropic, sem vínculo com essas empresas nem aprovação delas.

Todos os dados do projeto (entregas, motoristas, placas, notas fiscais, fotos, logs e endereços de e-mail) são sintéticos e fictícios, criados pelo gerador ou escritos à mão para os testes. Os nomes de cidades são municípios reais, usados só como rótulo. Qualquer semelhança com pessoas, veículos ou empresas reais é coincidência.

```mermaid
flowchart LR
    cron["cron<br>run_daily.sh"] --> cli["CLI<br>executar"]
    entrada["entregas.csv<br>operacoes.log<br>imagens/"] --> cli
    cli --> saida["data/output<br>PDF, fotos e resumo"]
    cli -->|SMTP| email["E-mail com o PDF<br>e alerta de saúde"]
    cli -->|"POST /v1/reports<br>com token"| api["API Flask<br>127.0.0.1:5000"]
    api --> banco[("SQLite")]
    banco --> painel["Painel<br>histórico e envio de CSV"]
    banco --> mcp["Servidor MCP<br>somente leitura"]
    banco --> backup["backup_db.sh<br>backups/"]
```

A CLI não depende da API: sem `API_TOKEN`, ou com a API fora do ar, a execução termina do mesmo jeito.

| Relatório PDF | E-mail no Mailpit |
|---|---|
| ![Primeira página do relatório, com totais e rejeições](docs/prints/relatorio-pdf.png) | ![E-mail com o PDF em anexo, aberto no Mailpit](docs/prints/mailpit.png) |

| Painel: lista de execuções | Painel: detalhe |
|---|---|
| ![Lista de execuções com status e contagens](docs/prints/painel/01-lista-claro-1440.png) | ![Detalhe de uma execução com as rejeições](docs/prints/painel/03-detalhe-claro-1440.png) |

Os outros prints, em tema escuro e no celular, estão em [`docs/prints/painel/`](docs/prints/painel/), e a versão anterior da interface, em [`docs/prints/versoes-teste-interface/`](docs/prints/versoes-teste-interface/).

**Neste README:** [instalação](#instalação) · [primeira execução](#primeira-execução) · [dados e relatórios](docs/dados-e-relatorios.md) · [execução diária](docs/operacao.md#execução-diária) · [Ansible](docs/operacao.md#preparação-da-máquina-com-ansible) · [API](docs/api.md) · [painel](docs/painel.md) · [MCP](docs/mcp.md) · [testes e CI](docs/verificacoes.md) · [segurança](#segurança) · [resposta a incidentes](#resposta-a-incidentes) · [cursos](#mapa-dos-cursos)

## Requisitos

- Linux (desenvolvido no Ubuntu 26.04)
- Python 3.14 com `venv`
- Git
- Docker com Compose, só para testar o e-mail com o Mailpit
- Ansible, só para preparar a máquina e agendar a execução

No Ubuntu 26.04, o Python 3.14 já é o do sistema:

```bash
sudo apt install git python3-venv
```

## Dependências

As diretas ficam em `requirements.in`; o `requirements.txt` traz todas, inclusive as transitivas, com versão exata e hash. Diretas:

| Pacote | Uso | Licença |
|---|---|---|
| `reportlab` | relatório PDF | BSD |
| `pillow` | imagens de comprovante | MIT-CMU |
| `psutil` | health check | BSD-3-Clause |
| `Flask` e `Jinja2` | API do histórico | BSD-3-Clause |
| `Flask-Limiter` | limite de requisições da API | MIT |
| `limits` | limite de PDFs e de envios por minuto no painel | MIT |
| `requests` | envio do resumo à API | Apache-2.0 |
| `waitress` | servidor da API e do painel | ZPL-2.1 |
| `mcp` | servidor MCP do histórico | MIT |

Entre as transitivas, só o `certifi` (certificados raiz usados pelo `requests`) tem licença não permissiva: MPL-2.0, usado sem modificação. As demais declaram licenças permissivas.

As fontes do painel, com licença, origem e SHA-256, estão em [docs/painel.md](docs/painel.md#fontes).

## Instalação

```bash
git clone https://github.com/Israelisl/ops-report.git
cd ops-report
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.txt -r requirements-dev.txt
cp .env.example .env
chmod 600 .env
```

O `requirements-dev.txt` só é necessário para os testes e as verificações. Com `--require-hashes`, o pip recusa qualquer pacote cujo arquivo não tenha o sha256 registrado.

Para adicionar ou atualizar uma dependência, edite o arquivo `.in` e gere os `.txt` de novo com o [pip-tools](https://pypi.org/project/pip-tools/), instalado num venv separado:

```bash
pip-compile --generate-hashes --strip-extras requirements.in
pip-compile --generate-hashes --strip-extras --allow-unsafe requirements-dev.in
```

## Primeira execução

O `.env.example` já aponta para o Mailpit local, então nenhum e-mail sai da máquina:

```bash
docker compose up -d
python -m ops_report gerar
python -m ops_report executar
```

O comando termina com código `2`, porque os dados gerados têm erros de propósito. O PDF e o resumo ficam em `data/output/<run_id>/`, e o e-mail aparece em http://localhost:8025. Sem o Docker, a execução também termina, com o aviso `e-mail não enviado`.

Para ver o histórico no [painel](docs/painel.md), preencha `API_TOKEN`, `PAINEL_SENHA` e `PAINEL_SEGREDO` no `.env`, deixe `python -m ops_report.web` rodando em outro terminal e execute de novo. Para rodar todo dia, veja [Preparação da máquina com Ansible](docs/operacao.md#preparação-da-máquina-com-ansible).

## Documentação

- [Dados e relatórios](docs/dados-e-relatorios.md): dados de entrada, relatório PDF e e-mail
- [Operação](docs/operacao.md): health check, execução diária e preparação da máquina com Ansible
- [API do histórico](docs/api.md): rotas, limites e envio pela CLI
- [Painel](docs/painel.md): telas, envio de CSV, histórico de demonstração e fontes
- [Servidor MCP](docs/mcp.md): tools, resource e prompt
- [Verificações](docs/verificacoes.md): testes, formato, segurança e CI
- [Depuração](docs/debugging.md): uma investigação com `git bisect`, `pdb` e `cProfile`

## Segurança

Para denunciar uma falha, veja o [SECURITY.md](SECURITY.md). O modelo de ameaças completo está no [AGENTS.md](AGENTS.md#modelo-de-ameaças); em resumo:

| Quem ou o quê | O que poderia tentar | Controle |
|---|---|---|
| Conteúdo do CSV, do log e das fotos | sair da pasta, injetar HTML ou SQL, esgotar memória, dar ordens a um agente de IA | validação por campo, tetos de tamanho, escape na saída, SQL parametrizado, retorno do MCP marcado como dado não confiável |
| Outro usuário da máquina | chamar a API, passar-se por ela para receber o token, ler arquivos, trocar uma pasta por link | conferência do dono da conexão nos dois lados, token, arquivos em `0600`, `data/` em `0700`, pastas abertas sem seguir link |
| Site aberto no navegador | alcançar a API local, enviar um CSV com a senha que o navegador guardou | conferência do `Host`, CORS desligado, token só no cabeçalho, `Origin` e token assinado no envio |
| Servidor SMTP | prender o envio, capturar a credencial | prazo total, teto de bytes e TLS com certificado verificado fora do loopback |
| Servidor no lugar da API | prender a execução, esgotar memória | prazo total, teto de bytes e redirecionamento nunca seguido |
| Dependência ou ação do CI adulterada | executar código | hash de cada pacote, ações por SHA, `pip-audit` e token do CI só de leitura |

Fora do escopo: quem já tem o mesmo usuário do programa, ou root, e quem tem acesso físico ao disco.

- **Dados sintéticos, sem criptografia em repouso.** Banco, PDFs e backups ficam protegidos só pelas permissões. Em uso real, criptografe o disco.
- **API só no loopback.** Ela fala HTTP sem TLS e só atende o próprio usuário da máquina. Para acesso de fora, seria preciso colocá-la atrás de um proxy com TLS e rever as conferências de `Host` e de dono da conexão; nunca mude só o endereço de escuta.

Riscos que continuam, conhecidos e aceitos:

- Os limites por minuto ficam na memória do processo e zeram quando a API reinicia.
- Muitas conexões lentas do próprio usuário podem ocupar as 20 conexões do servidor; cada uma cai depois de 30 s sem tráfego.
- O token do formulário de envio pode ser usado mais de uma vez dentro dos 30 minutos. Ele só serve junto com a senha e o `Origin` certos.
- O modelo de IA que usa o servidor MCP pode obedecer a um texto malicioso do histórico, mesmo com o aviso de dado não confiável.

### Rotação do token e da senha

1. Gere o valor novo: `python -c "import secrets; print(secrets.token_urlsafe(32))"` (`24` para `PAINEL_SENHA`).
2. Troque `API_TOKEN`, `PAINEL_SENHA` ou `PAINEL_SEGREDO` no `.env`.
3. Reinicie a API (`Ctrl+C` e `python -m ops_report.web`). O valor antigo deixa de valer na hora (com o `PAINEL_SEGREDO`, um formulário já aberto precisa ser recarregado), e a CLI lê o novo na execução seguinte.

## Resposta a incidentes

Seis passos para três cenários.

### Token da API vazado

1. **Preparação:** o token fica só no `.env` em `0600` e nunca vai para o log (`test_token_nunca_vai_para_o_log`).
2. **Detecção:** procure `autenticação recusada` ou `relatório gravado` fora de hora no log da API, que sai no terminal onde ela roda.
3. **Análise:** compare as execuções do painel com as de `data/output/`: `ls data/output`. Um `run_id` sem pasta, com menos de 30 dias, não veio da CLI desta máquina.
4. **Contenção:** pare a API com `Ctrl+C`.
5. **Erradicação:** gere outro token e troque no `.env` ([rotação](#rotação-do-token-e-da-senha)); token fraco impede a partida (`test_token_com_poucos_caracteres_distintos_e_recusado`).
6. **Recuperação:** suba a API com `python -m ops_report.web`, confira que o token antigo dá `401` (`test_sem_token_ou_com_token_invalido_da_401`) e, se houver registro falso, [restaure o backup](docs/operacao.md#backup-do-banco).

### Segredo enviado ao Git

1. **Preparação:** o `.env` está no `.gitignore` e o job `segredos` roda o Gitleaks em todo PR.
2. **Detecção:** o job falha, ou localmente: `docker run --rm -v "$PWD:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.24.3 git /repo --redact`.
3. **Análise:** ache os commits e as branches com `git log --all --oneline -- <arquivo>`.
4. **Contenção:** revogue o segredo primeiro ([rotação](#rotação-do-token-e-da-senha)). Depois do push, considere-o lido, mesmo que o commit seja apagado.
5. **Erradicação:** só então limpe o histórico com `git filter-repo --invert-paths --path <arquivo>`. Na `main`, o force push é bloqueado pela regra da branch e exige suspendê-la pelo tempo da limpeza.
6. **Recuperação:** rode o Gitleaks de novo. Ignorar o achado em código ou configuração não é aceito (`TesteGitleaksIgnore`).

### Entrada maliciosa nos dados

1. **Preparação:** teste as defesas com `python -m ops_report gerar --hostil` e depois `python -m ops_report executar`.
2. **Detecção:** a linha vira rejeição, a execução termina com código `2` e o log mostra o valor escapado: `grep rejeitada data/logs/ops-report.log`.
3. **Análise:** veja linha, campo e motivo no PDF, no painel ou na tool `listar_rejeicoes`.
4. **Contenção:** nenhuma ação na execução; a linha não entra nos totais nem nas fotos (`test_payloads_maliciosos_viram_rejeicao_por_formato`).
5. **Erradicação:** corrija ou bloqueie a origem do arquivo. Se o payload é de um tipo novo, acrescente um teste com ele antes de mexer na validação.
6. **Recuperação:** rode `python -m ops_report executar` com o arquivo corrigido e confira que nada foi interpretado na saída (`test_markup_de_imagem_e_link_nao_le_arquivo_nem_busca_url`, `test_xss_gravado_direto_sai_escapado`).

## Mapa dos cursos

| Curso | Onde aparece |
|---|---|
| 1. Crash Course on Python | `dataclass`, funções, coleções e módulos em `ops_report/` |
| 2. Using Python to Interact with the Operating System | CSV, regex, logs, `argparse`, permissões Unix, Bash (`scripts/run_daily.sh`) e `unittest` |
| 3. Introduction to Git and GitHub | uma branch por mudança, PRs, tags e `git bisect` |
| 4. Troubleshooting and Debugging Techniques | logging, falhas parciais, `pdb` e `cProfile` ([docs/debugging.md](docs/debugging.md)) |
| 5. Configuration Management and the Cloud | Ansible, cron e CI com GitHub Actions |
| 6. Automating Real-World Tasks with Python | Pillow, ReportLab, e-mail, `psutil`, `requests` e API Flask |
| Introduction to MCP | servidor em Python com tools, resource e prompt |
| MCP: Advanced Topics | transporte stdio, log e notificações de progresso |

Os seis primeiros são do Google IT Automation with Python Professional Certificate; os dois últimos, da Anthropic.

## Licença

[MIT](LICENSE). As fontes do painel seguem a SIL Open Font License 1.1.

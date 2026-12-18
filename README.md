# ops-report

Aplicação prática de automação Python, administração de sistemas e servidor MCP.

O objetivo é uma ferramenta de linha de comando, executada todo dia, que valida dados sintéticos de entregas, gera um relatório em PDF, envia por e-mail, checa a saúde da máquina e registra cada execução numa API própria. O projeto aplica o conteúdo do Google IT Automation with Python Professional Certificate e dos cursos de MCP da Anthropic.

**Status:** em desenvolvimento. Por enquanto existem o contrato de dados, o gerador de dados sintéticos, a validação do CSV, a análise do log, o processamento das fotos e o relatório em PDF.

## Requisitos

- Linux (desenvolvido no Ubuntu 26.04)
- Python 3.14 com `venv`
- Git

## Instalação

```bash
git clone git@github.com:Israelisl/ops-report.git
cd ops-report
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
```

## Dados de entrada

Todos os dados são sintéticos. Para gerá-los em `data/input/`:

```bash
python -m ops_report.generator
```

| Opção | Padrão | Efeito |
|---|---|---|
| `--seed N` | `42` | A mesma seed gera sempre os mesmos arquivos |
| `--proporcao-erros P` | `0.1` | Fração das entregas com um erro proposital (de `0` até menos de `1`) |
| `--maliciosos` | desligado | Acrescenta 5 entregas com entradas hostis, usadas para testar as defesas |

São gerados `entregas.csv` (200 entregas), `operacoes.log` (300 linhas) e `imagens/` (20 comprovantes em JPEG). Uma mesma foto pode comprovar mais de uma entrega.

### Contrato do `entregas.csv`

UTF-8, separado por vírgula, com cabeçalho e as colunas nesta ordem. O arquivo tem no máximo 5 MiB e 10.000 linhas de dados; campos de texto não aceitam quebra de linha nem caracteres de controle.

| Campo | Tipo | Formato e regras |
|---|---|---|
| `id` | inteiro | Sequencial, a partir de 1 |
| `data` | data | `AAAA-MM-DD`, não pode ser futura |
| `placa` | texto | Antiga (`ABC1234`) ou Mercosul (`ABC1D23`), maiúsculas e sem hífen |
| `motorista` | texto | De 2 a 60 caracteres: letras (inclusive acentuadas), espaço, ponto, hífen e apóstrofo. Começa com letra; ponto, hífen e apóstrofo só depois de uma letra (`J. Silva`, `D'Ávila`, `Ana-Maria`) |
| `origem` | texto | Cidade |
| `destino` | texto | Cidade |
| `nf` | texto | 9 dígitos, única no arquivo |
| `peso_kg` | decimal | Ponto decimal, duas casas, maior que zero |
| `valor_frete` | decimal | Em reais, ponto decimal, duas casas, maior que zero |
| `status` | texto | `entregue`, `pendente` ou `devolvida` |
| `foto_comprovante` | texto | Nome do arquivo em `imagens/`. Obrigatório se `entregue`, opcional nos outros casos |

Os erros propositais são: placa inválida, peso negativo, NF duplicada, data futura, status inválido e foto ausente.

### Formato do `operacoes.log`

```
AAAA-MM-DD HH:MM:SS NÍVEL mensagem
```

`NÍVEL` é `INFO`, `WARNING` ou `ERROR`. Nas linhas `ERROR`, a mensagem tem a forma `tipo: detalhe`.

Na análise, o log é lido linha a linha e resumido em contagem por nível, erros por tipo (os 20 mais frequentes; o resto, e todo tipo novo depois de 1.000 distintos, soma em `outros`) e erros por hora. Uma linha que foge do formato (data ou hora inexistente, nível desconhecido, caractere de controle, mais de 500 caracteres) é contada e entra entre as 5 amostras, sem interromper a leitura. Erro sem `tipo: detalhe` reconhecível é contado como `outros`. Arquivo ausente, ilegível ou acima de 5 MiB vira falha técnica no resumo, sem derrubar a execução.

### Fotos de comprovante

Cada foto citada em `foto_comprovante` é lida de `imagens/` e gravada numa pasta de saída separada, como JPEG com no máximo 1600 px no lado maior e uma miniatura de 200 px em `miniaturas/`, sempre mantendo a proporção. Áreas transparentes viram fundo branco. Os originais nunca são alterados, e a pasta de saída não pode ficar dentro da de imagens nem contê-la.

Uma foto é recusada, sem interromper as demais, quando:

- o nome foge do formato do CSV ou o caminho, depois de resolvido, sai de `imagens/` (inclusive por link simbólico);
- o arquivo não existe ou passa de 10 MiB;
- o conteúdo não é JPEG nem PNG, ou não confere com a extensão;
- a imagem tem mais de 24 milhões de pixels (checado antes de decodificar);
- os dados estão corrompidos;
- dois nomes gerariam o mesmo arquivo de saída (`a.jpg` e `a.png`).

## Relatório PDF

O relatório de cada execução se chama `relatorio-AAAA-MM-DD-<run_id>.pdf`. O `run_id` só aceita letras, dígitos, `_` e `-` (até 64 caracteres), porque entra no nome do arquivo. O PDF traz:

- cabeçalho com o `run_id` e a data;
- totais: entregas no arquivo, válidas, rejeitadas, falhas técnicas, peso total e frete total (os dois somam só as válidas);
- tabela de rejeições com linha, campo, valor e motivo (até 500; as demais são só contadas);
- resumo do log: linhas por nível, erros por tipo e por hora, linhas fora do padrão com as amostras, ou o motivo de o log não ter sido analisado;
- miniaturas dos comprovantes (até 40) e o número de fotos recusadas.

Todo texto que vem do CSV ou do log é escapado antes de virar parágrafo, então marcação como `<script>`, `<img src="file:...">` ou `<a href>` aparece como texto e nunca é interpretada. Uma miniatura ilegível é pulada com um aviso no log, sem impedir o relatório. O arquivo é gravado primeiro com o sufixo `.tmp` e só depois renomeado, para que um PDF pela metade nunca fique com o nome final.

## Verificações

```bash
python -m unittest discover -s tests -v
bandit -r ops_report -ll
pip-audit -r requirements.txt
ruff format --check .
```

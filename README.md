# ops-report

Aplicação prática de automação Python, administração de sistemas e servidor MCP.

O objetivo é uma ferramenta de linha de comando, executada todo dia, que valida dados sintéticos de entregas, gera um relatório em PDF, envia por e-mail, checa a saúde da máquina e registra cada execução numa API própria. O projeto aplica o conteúdo do Google IT Automation with Python Professional Certificate e dos cursos de MCP da Anthropic.

**Status:** em desenvolvimento. Por enquanto existe só a estrutura inicial do projeto.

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

## Verificações

```bash
python -m unittest discover -s tests -v
bandit -r ops_report -ll
pip-audit -r requirements.txt
ruff format --check .
```

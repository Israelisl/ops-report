# Verificações

[Voltar ao README](../README.md)

```bash
python -m unittest discover -s tests -v
python -m scripts.contraste
ruff format --check .
bandit -r ops_report -ll
pip-audit -r requirements.txt --strict
pip-audit -r requirements-dev.txt --strict
ansible-lint ansible/
```

O CI (`.github/workflows/ci.yml`) roda em todo PR e em cada push na `main`, no Ubuntu 26.04 com Python 3.14:

| Job | O que confere |
|---|---|
| `testes` | `unittest` e formato (`ruff format --check`) |
| `seguranca` | Bandit e `pip-audit` sobre os dois `requirements` |
| `segredos` | Gitleaks (versão fixa 8.24.3) no histórico |
| `ansible` | `ansible-lint` |

O token do CI só lê o repositório, as ações são fixadas pelo SHA do commit e nenhum segredo do projeto é usado; `tests/test_ci.py` recusa um workflow que fuja disso. O Dependabot propõe atualizações toda semana.

Um falso positivo do Gitleaks só pode ser ignorado no `.gitleaksignore`, pela impressão digital (commit, arquivo, regra e linha), com um comentário de justificativa logo acima e apenas em `tests/`; um teste recusa qualquer outra forma.

O [docs/debugging.md](docs/debugging.md) registra uma investigação completa com `git bisect` e `pdb` e a leitura do profile com `cProfile`.

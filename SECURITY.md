# Política de segurança

## Como denunciar

Use o canal privado do GitHub: na aba **Security** deste repositório, **Report a vulnerability** ([link direto](https://github.com/Israelisl/ops-report/security/advisories/new)). Não abra issue nem PR público com os detalhes.

Inclua a versão (tag ou commit), os passos para reproduzir, o que um atacante consegue com isso e, se tiver, a correção sugerida. Use só dados sintéticos: nunca envie senha, token ou dado pessoal real.

## O que esperar

Projeto de estudo mantido por uma pessoa, sem prazo garantido nem recompensa. A denúncia é lida e respondida no próprio canal, e a correção sai com um teste que a prova e crédito a quem avisou, se a pessoa quiser.

## Versões

Só a última versão publicada e a `main` recebem correção.

## Escopo

Vale qualquer entrada não confiável tratada pelo programa: CSV, log, imagens, resposta do servidor SMTP, corpo e cabeçalhos da API, argumentos das tools do MCP e texto lido do banco, além do CI e das dependências. O modelo de ameaças, com o que fica de fora, está no [AGENTS.md](AGENTS.md#modelo-de-ameaças).

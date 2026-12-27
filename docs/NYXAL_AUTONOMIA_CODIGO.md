# Nyxal — autodesenvolvimento de código governado

## O que a capacidade faz

A ferramenta `iniciar_autonomia_codigo` liga o diálogo local ao ciclo de desenvolvimento em `nixal_autonomia_codigo.py`. Dado um objetivo explícito, a Nyxal:

1. verifica que o checkout Git configurado é a raiz do repositório, está em uma branch nomeada e não tem alterações de código rastreadas pendentes; alterações de estado operacional explicitamente permitidas permanecem fora da cópia candidata;
2. fixa o SHA-base e cria uma branch e uma `git worktree` descartáveis fora da árvore ativa;
3. permite ao modelo local inventariar, pesquisar, ler e escrever arquivos textuais permitidos apenas nessa worktree;
4. limita o escopo a 12 arquivos e 512 KiB por ciclo, sem ferramenta de shell, instalação, rede ou acesso a credenciais/estado operacional;
5. verifica os arquivos alterados, compila sintaticamente os módulos Python e executa `git diff --check`;
6. escolhe até oito testes já versionados no SHA-base relacionados aos módulos tocados e executa esses testes em `bubblewrap`, com namespace de rede isolado, raiz somente-leitura, worktree como único destino persistente gravável e HOME/`/tmp` temporários descartáveis;
7. tenta até duas rodadas de correção quando a validação falha;
8. se tudo passar, registra um commit somente na branch candidata e salva um relatório JSON com evidências. Caso contrário, descarta branch/worktree do candidato.

Os testes são restaurados temporariamente a partir do SHA-base antes de serem executados. Um teste recém-escrito ou alterado pelo próprio modelo nunca é usado para provar que seu código está correto.

## Limites deliberados

O ciclo **não** faz push, abre PR, integra, altera `main`, promove mudanças, executa deploy, instala dependências, treina pesos, toca em unidades systemd nem altera dados de runtime. O commit candidato é um artefato revisável, não uma autorização de integração. Revisão humana, CI/Qodana/CodeRabbit e os gates N9/LLC continuam necessários antes de qualquer promoção.

Se não houver `bubblewrap`, testes confiáveis na base, Ollama local ou uma base Git segura, o ciclo falha fechado. Modificações rastreadas fora da allowlist operacional continuam bloqueando a execução. Arquivos operacionais permitidos não são copiados para a worktree: o candidato sempre parte do `HEAD` e o estado vivo permanece intacto. Ele não afirma que uma alteração funciona só porque foi escrita.

## Requisitos locais

- Repositório Git completo em `~/Nyxal`, em branch de trabalho nomeada. Alterações de código/configuração rastreadas bloqueiam o ciclo; somente modificações de conteúdo nos arquivos operacionais listados no código são excluídas da base candidata. Arquivos não rastreados ficam fora da worktree e não são incorporados.
- Python 3.12+ do ambiente virtual já usado pela Nyxal.
- Ollama acessível somente em `http://127.0.0.1:11434`.
- Um modelo listado no Ollama com suporte a tool-calling. Ordem de procura: `qwen2.5-coder:3b`, `qwen2.5-coder:7b`, `qwen2.5:3b`, `qwen2.5:7b`, `qwen3:4b`.
- `bubblewrap` instalado no Linux. Em distribuições Debian/Ubuntu/Linux Mint: `sudo apt install bubblewrap`.

Para autocodificação, prefira `qwen2.5-coder:3b` ou `qwen2.5-coder:7b`. O suporte a tool-calling é documentado para Qwen2.5 e Qwen2.5-Coder no Ollama; não presuma que um modelo multimodal/visual tenha o mesmo suporte. Caso nenhum modelo compatível esteja instalado, use `ollama pull qwen2.5-coder:3b`. A instalação depende do espaço em disco disponível.

## Ativação explícita

Edite `~/.config/nyxal/nyxal.env` localmente, mantendo o arquivo privado (`chmod 600`). Não coloque tokens ou segredos no repositório. Adicione:

```dotenv
NYXAL_ENABLE_AUTONOMOUS_CODING=1
NYXAL_AUTONOMY_REPOSITORY=/caminho/absoluto/para/Nyxal
NYXAL_AUTONOMY_OLLAMA_URL=http://127.0.0.1:11434
NYXAL_AUTONOMY_MODEL=qwen2.5-coder:3b
```

Substitua o valor pelo caminho absoluto do checkout Git da Nyxal no seu computador. `NYXAL_AUTONOMY_MODEL` deve corresponder exatamente a um modelo de `ollama list`; pode ser omitido para seleção automática entre modelos com tool-calling documentado. A capacidade exige também `NYXAL_FUNCTION_CALLING_ENABLED` ativo (o padrão do diálogo é `true`). O flag independente não habilita abrir aplicativos, salvar notas, criar lembretes ou escrita do workspace. Reinicie a API para recarregar o ambiente:

```bash
systemctl --user restart nyxal-api.service
systemctl --user status nyxal-api.service --no-pager
```

## Como solicitar um ciclo

Na conversa com a Nyxal, use uma ordem explícita e delimitada, por exemplo:

> Inicie um ciclo de autodesenvolvimento para corrigir o erro de tipagem identificado em `nixal_modulo.py`, preservando os contratos existentes.

O resultado informa branch candidata, worktree, commit, testes executados e caminho do relatório em `~/.local/state/nyxal/autonomia-codigo/relatorios/`. Abra a branch candidata, faça revisão do diff, rode CI/Qodana/CodeRabbit e só depois siga o processo de aprovação N9. A Nyxal não promove o próprio código.

## Diagnóstico de falha

- `checkout tem alterações rastreadas fora da allowlist operacional`: preserve o estado, faça backup e revise/commite ou isole conscientemente a alteração de código. Modificações somente em `capacidades_nixal.json` (e outros nomes explicitamente allowlisted) são mantidas no checkout ativo e excluídas da worktree candidata. Não use `git reset` automático.
- `modelo ... não instalado` ou nenhum modelo compatível: confira `ollama list` e ajuste `NYXAL_AUTONOMY_MODEL` ou instale `qwen2.5-coder:3b`.
- `sandbox_indisponivel`: instale `bubblewrap` e verifique se o kernel permite user namespaces para o usuário do serviço.
- `sem_testes_confiaveis`: adicione testes versionados na branch-base e associe-os ao módulo alterado. Não desabilite esse gate para forçar um falso sucesso.
- `testes_falharam`: consulte o relatório, incluindo stdout/stderr limitados, e corrija a causa antes de solicitar novo ciclo.

O antigo ponto de entrada `nixal_supervisor_desenvolvimento.py` agora é apenas uma fachada para este motor; não mantém mais um caminho paralelo de escrita direta no checkout nem execução de testes com as permissões do host.

Esta capacidade é um ciclo único acionado por pedido explícito, com limite total de 20 minutos, no máximo 18 respostas do modelo, 32 chamadas de ferramenta, 12 arquivos, 512 KiB de edições, 8 testes e 6 minutos de execução total da suíte. A execução recorrente e a promoção automática não são ligadas por padrão.

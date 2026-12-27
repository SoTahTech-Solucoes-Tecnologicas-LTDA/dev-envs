# Guia rápido

Depois de executar `./setup.sh`, abra outro terminal ou rode `source ~/.bashrc`. Os comandos ficam disponíveis de qualquer pasta. `pessoal`, `trabalho` e `pesquisa` são exemplos de nomes escolhidos por você.

```bash
# Primeira instalação: assistente, construção e inicialização.
./setup.sh --start

# Preparar sem Docker; por padrão também instala os comandos no usuário.
./setup.sh --env pessoal --env trabalho --no-build
# Em uma instalação nova, acrescente --no-commands para não configurar o Bash.

# Construir/iniciar depois.
dev-ctl build
dev-ctl up all
dev-ctl status

# Contas independentes e troca de perfil.
dev-ctl login codex trabalho
dev-ctl profile add codex pesquisa
dev-ctl login codex pesquisa
dev-ctl switch trabalho codex pesquisa

# Git e aliases SSH por perfil (sem alterar os remotes dos repositórios).
dev-ctl identity trabalho "Seu Nome" "voce@empresa.example"
dev-ctl ssh-key trabalho ~/.ssh/id_ed25519_trabalho
dev-ctl ssh-alias add trabalho github-trabalho
dev-ctl ssh-alias list

# Terminal e editor (usam a pasta atual se estiver montada no ambiente).
dev-ctl enter trabalho
dev-ctl code trabalho
dev-ctl code trabalho --root        # Força a raiz /workspace.

# Pasta externa: a montagem permanece até unmount.
dev-ctl mount trabalho ~/projetos/app app
dev-ctl code trabalho /ext/app
dev-ctl mounts trabalho
dev-ctl unmount trabalho app

# Criar outro container usando os perfis do ambiente trabalho.
dev-ctl new-env experimento trabalho
dev-ctl up experimento

# Comandos preservam cada argumento literalmente.
dev-ctl run trabalho python3 -c 'print("Olá")'
# Para pipes, redirecionamentos e expansão de shell, peça Bash explicitamente.
dev-ctl run trabalho bash -lc 'node --version && python3 --version'

# Pacotes globais e locais (npm, pnpm/pnpx e uv); os comandos rodam no Docker.
dev-pkg global npm install typescript
dev-pkg global pnpm add typescript
dev-pkg trabalho local uv install ruff
dev-pkg trabalho node lts
dev-pkg trabalho python 3.12

# CLI instalada no computador, usando as contas do cofre.
with-env trabalho gh auth status

# Verificar e atualizar todas as ferramentas (CLIs, gh, uv/Python, pnpm/pnpx, npm, pipx, cargo)
# sem precisar subir os daemons DinD quando os ambientes estão parados.
dev-ctl update --check
dev-ctl update
dev-ctl autoupdate status          # Padrão: auto (ou mode notify / off)
dev-ctl update-cli all             # Atalho específico das 3 CLIs de IA

# Aplicar mudanças no Dockerfile ou nos scripts de docker/.
dev-ctl build
dev-ctl up all

# Disco e limpeza segura (sem reiniciar ambientes).
dev-ctl disk                       # Resumo de host, cofre, workspaces e DinD
dev-ctl disk --deep                # Inclui camada gravável dos containers e Docker do host
dev-ctl prune --dry-run            # Simula limpeza de cache DinD, <none>, caches e /tmp inativo
dev-ctl prune --safe-auto          # Limpeza automática segura (DinD c/ limite, caches, /tmp >48h, extensionsCache, agy.*.old, releases Codex)
dev-ctl prune trabalho             # Limpa build cache, imagens <none>, caches de pacotes e /tmp >48h
dev-ctl prune trabalho --tmp --tmp-max-age 24h    # Limpa só /tmp inativo (>24h e sem arquivo aberto)
dev-ctl prune trabalho --vscode-cache             # Limpa extensionsCache e bins antigos do VS Code Server
dev-ctl prune --anonymous-volumes --host --yes    # Remove apenas volumes anônimos (64 hex) sem vínculo
dev-ctl prune --agent-data --older-than 30d --yes # Remove agy.*.old, releases Codex e sessões >30 dias
dev-ctl autoprune status           # Alertas de disco e timer systemd (--user) a cada 6h
dev-ctl autoprune mode safe        # Ativa limpeza não destrutiva automática (ou notify / off)

# Parar e voltar depois: dados preservados.
dev-ctl down all
dev-ctl up all
```

Dentro do container:

```bash
cli-status
use-cli codex pesquisa             # Só este terminal.
use-cli reset
cli-run codex pesquisa codex login status  # Só este comando.
switch-cli codex pesquisa          # Padrão persistente para novos processos.
cli-login gh trabalho
agy                               # Interativo, com a conta persistente selecionada.
proj meu-projeto
```

Exportação e migração:

```bash
dev-ctl export-kit           # Código público; sem configurações e contas.
dev-ctl backup               # Privado: contém credenciais; guarde fora do GitHub.
dev-ctl vault-encrypt        # Privado e criptografado; requer age.
```

O pacote privado exclui os projetos de `workspaces/`, as camadas `vault/shared`, `vault/_local`, o histórico de Bash e os volumes Docker. Ele copia arquivos dos perfis com filtros; pode incluir skills, plugins, memórias e bancos `.db` desses perfis. Não é um backup completo da instalação. Veja [o conteúdo e os limites](docs/MIGRACAO-E-PUBLICACAO.md).

Para selecionar o ambiente dos `cli-*` no host, use `dev-ctl default-env trabalho`. Para migrar a versão antiga sem apagá-la, siga [este guia](docs/MIGRAR-INSTALACAO-ANTIGA.md).

## Login a partir de outra máquina (SSH)

```bash
dev-ctl login codex pesquisa --device-auth  # Informe o código no navegador.
cli-login codex pesquisa --code             # Mesmo fluxo pelo wrapper no host.
dev-ctl login claude trabalho --sso
dev-ctl login gh trabalho --web               # Informe o código no navegador.
dev-ctl login agy pessoal                     # Cole o código ou URL de retorno no terminal.

# Credenciais disponíveis em variáveis de ambiente (entrada padrão).
printenv OPENAI_API_KEY | dev-ctl login codex pesquisa --with-api-key
printenv CODEX_ACCESS_TOKEN | dev-ctl login codex pesquisa --with-access-token
printenv GH_TOKEN | dev-ctl login gh trabalho --with-token

dev-ctl login codex --help
dev-ctl login claude --help
dev-ctl login gh --help
```

Para Claude e Antigravity, abra a URL exibida no navegador da sua máquina e siga a instrução de colar o código no terminal remoto. No Codex, o login por dispositivo pode exigir habilitar a autenticação por código nas configurações de segurança da conta ou organização ChatGPT.

Os comandos de login do host usam containers temporários. Com uma imagem que já tenha os CLIs compatíveis, as novas opções funcionam após atualizar o código do host, sem reconstruir os ambientes. Veja todos os modos e opções no [guia completo](docs/GUIA-COMPLETO-DE-USO.md#autenticação-local-e-remota).

## Ferramentas adicionais

- [Antigravity CLI (agy): login e atualização](docs/ANTIGRAVITY.md).
- [n8n-agent: publicar uma versão e atualizar os ambientes](docs/N8N-AGENT-ATUALIZACAO.md).

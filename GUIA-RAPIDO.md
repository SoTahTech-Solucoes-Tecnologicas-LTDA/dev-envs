# Guia rápido

Depois de executar `./setup.sh`, abra outro terminal ou rode `source ~/.bashrc`. Os comandos ficam disponíveis de qualquer pasta. `pessoal`, `trabalho` e `pesquisa` são exemplos de nomes escolhidos por você.

```bash
# Primeira instalação: assistente, construção e inicialização.
./setup.sh --start

# Só preparar arquivos; permite configurar antes de instalar Docker.
./setup.sh --env pessoal --env trabalho --no-build

# Construir/iniciar depois.
dev-ctl build
dev-ctl up all
dev-ctl status

# Contas independentes e troca de perfil.
dev-ctl login codex trabalho
dev-ctl profile add codex pesquisa
dev-ctl login codex pesquisa
dev-ctl switch trabalho codex pesquisa

# Terminal e editor.
dev-ctl enter trabalho
dev-ctl code trabalho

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

# Pacotes globais e locais; os comandos rodam no Docker.
dev-pkg global npm install typescript
dev-pkg trabalho local uv install ruff
dev-pkg trabalho node lts
dev-pkg trabalho python 3.12

# CLI instalada no computador, usando as contas do cofre.
with-env trabalho gh auth status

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
proj meu-projeto
```

Exportação e migração:

```bash
dev-ctl export-kit           # Código público; sem configurações e contas.
dev-ctl backup               # Privado: contém credenciais; guarde fora do GitHub.
dev-ctl vault-encrypt        # Privado e criptografado; requer age.
```

O pacote privado não inclui projetos, pacotes instalados nem dados do Docker aninhado. Veja [migração](docs/MIGRACAO-E-PUBLICACAO.md).

Para selecionar o ambiente dos `cli-*` no host, use `dev-ctl default-env trabalho`. Para migrar a versão antiga sem apagá-la, siga [este guia](docs/MIGRAR-INSTALACAO-ANTIGA.md).

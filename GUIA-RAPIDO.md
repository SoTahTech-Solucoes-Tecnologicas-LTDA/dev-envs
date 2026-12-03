# Guia rápido

Use os comandos abaixo na raiz do projeto. `pessoal`, `trabalho` e `pesquisa` são exemplos de nomes escolhidos por você.

```bash
# Primeira instalação: assistente, construção e inicialização.
./setup.sh --start

# Só preparar arquivos; permite configurar antes de instalar Docker.
./setup.sh --env pessoal --env trabalho --no-build

# Construir/iniciar depois.
./bin/dev-ctl build
./bin/dev-ctl up all
./bin/dev-ctl status

# Contas independentes e troca de perfil.
./bin/dev-ctl login codex trabalho
./bin/dev-ctl profile add codex pesquisa
./bin/dev-ctl login codex pesquisa
./bin/dev-ctl switch trabalho codex pesquisa

# Terminal e editor.
./bin/dev-ctl enter trabalho
./bin/dev-ctl code trabalho

# Pasta externa: a montagem permanece até unmount.
./bin/dev-ctl mount trabalho ~/projetos/app app
./bin/dev-ctl code trabalho /ext/app
./bin/dev-ctl mounts trabalho
./bin/dev-ctl unmount trabalho app

# Criar outro container usando os perfis do ambiente trabalho.
./bin/dev-ctl new-env experimento trabalho
./bin/dev-ctl up experimento

# Comandos preservam cada argumento literalmente.
./bin/dev-ctl run trabalho python3 -c 'print("Olá")'
# Para pipes, redirecionamentos e expansão de shell, peça Bash explicitamente.
./bin/dev-ctl run trabalho bash -lc 'node --version && python3 --version'

# Pacotes globais e locais; os comandos rodam no Docker.
./bin/dev-pkg global npm install typescript
./bin/dev-pkg trabalho local uv install ruff
./bin/dev-pkg trabalho node lts
./bin/dev-pkg trabalho python 3.12

# CLI instalada no computador, usando as contas do cofre.
./bin/with-env trabalho gh auth status

# Parar e voltar depois: dados preservados.
./bin/dev-ctl down all
./bin/dev-ctl up all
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
./bin/dev-ctl export-kit           # Código público; sem configurações e contas.
./bin/dev-ctl backup               # Privado: contém credenciais; guarde fora do GitHub.
./bin/dev-ctl vault-encrypt        # Privado e criptografado; requer age.
```

O pacote privado não inclui projetos, pacotes instalados nem dados do Docker aninhado. Veja [migração](docs/MIGRACAO-E-PUBLICACAO.md).

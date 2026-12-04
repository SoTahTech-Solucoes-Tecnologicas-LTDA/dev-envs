# Como contribuir

Use dados fictícios, perfis vazios e pastas temporárias. Não envie credenciais, configurações pessoais, transcrições de CLIs ou projetos presentes nos workspaces.

## Verificação sem Docker

Na raiz:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 tests/check-shell.py
```

Os testes cobrem configuração repetida, herança de perfis, caminhos com espaços, argumentos literais, identidade Git, montagens, estado sem execução de shell, exportação pública e restauração segura de backups. Também cobrem importação de credenciais agy com dados fictícios, recusa de sobrescrita e a exigência de seleção persistente desse CLI. Não fazem login real nem executam prompts nos modelos.

O CI executa os testes offline e a verificação de sintaxe em pushes e pull requests. O job Docker roda somente quando o workflow é iniciado manualmente por `workflow_dispatch`.

## Integração com Docker

Este teste cria dois projetos temporários com nomes únicos, daemons próprios e cofres vazios. Não reinicia ambientes existentes. Ele baixa imagens se necessário e limpa os projetos/volumes de teste ao terminar.

```bash
docker build -t dev-envs-validation:local \
  --build-arg USER_UID="$(id -u)" --build-arg USER_GID="$(id -g)" docker
docker pull alpine:latest
python3 tests/docker-isolation.py --image dev-envs-validation:local
```

Não precisa autenticar nas CLIs. O teste verifica binários instalados, seleção e persistência de perfis, argumento literal, identidade Git, criação aninhada de imagem/Compose, bind mounts, HTTP, separação de recursos e persistência dos volumes Docker.

## Estrutura do código

- `bin/` e `setup.sh`: entradas Bash do host.
- `lib/dev_envs.py`: controlador, configuração, modelo Compose e backups.
- `docker/`: imagem e scripts executados nos ambientes.
- `docker/container-scripts/dev-common.sh`: validação, estado e seleção de perfis.
- `tests/`: regressões offline e integração opcional.

Mantenha a descoberta (`status --json`) sem efeitos colaterais. Passe comandos como argumentos literais; use shell somente quando solicitado explicitamente. Alterações no formato de configuração precisam preservar dados existentes ou documentar a migração. Revise a exportação pública quando adicionar novas pastas distribuídas.

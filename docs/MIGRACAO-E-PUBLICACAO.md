# Migração e publicação

## Projeto público e instalação pessoal

O repositório contém código e exemplos neutros. Sua instalação cria diretórios ignorados pelo Git:

| Caminho | Conteúdo local |
| --- | --- |
| `.dev-envs/settings.json` | Namespace e imagem desta instalação |
| `envs/<nome>/config.json` | Perfis, portas e pastas externas |
| `envs/<nome>/compose.generated.json` | Modelo Compose regenerado pelo controlador |
| `vault/` | Contas, identidades Git, chaves, ferramentas e estado |
| `workspaces/` | Seus projetos e transferência |
| `backups/` | Pacotes privados e exportações |
| `config.local.json` | Sua configuração inicial opcional |

Para começar do zero, basta clonar o repositório e executar o setup. Não copie o cofre, os workspaces, os backups, as pastas de ferramentas do usuário ou o `.git` de outra pessoa.

A versão pública não inclui documentação de planejamento particular nem propostas de aplicações ainda não implementadas. Seu escopo é a instalação e o gerenciamento dos ambientes de desenvolvimento.

Para copiar a instalação antiga com arquivos `.env` e Compose, veja [Migrar a instalação anterior](MIGRAR-INSTALACAO-ANTIGA.md). O procedimento abaixo é para backups gerados pela versão nova.

## Levar suas contas para outro computador

No computador antigo:

```bash
./bin/dev-ctl down all
./bin/dev-ctl vault-encrypt /caminho/privado/minhas-contas.age
```

`age` é uma dependência opcional do host. Instale pelo gerenciador de pacotes de sua distribuição ou siga o [projeto oficial](https://age-encryption.org/). A senha é pedida interativamente e não deve ser gravada no repositório.

Em uma cópia nova do código, antes de executar o setup:

```bash
./bin/dev-ctl vault-decrypt /caminho/privado/minhas-contas.age
# Revise caminhos em envs/*/config.json: pastas externas podem ter mudado.
./setup.sh --start
```

A restauração exige destinos vazios. O backup guarda definições de ambientes, namespace, arquivos de credenciais, configurações e chaves dedicadas. Exclui projetos, ferramentas globais, runtimes locais, históricos de conversa/terminal, caches e bancos SQLite. Reinstale seus pacotes e skills compartilhados conforme a sua seleção. Tokens podem expirar, ser revogados ou depender do keyring original; faça novo login se necessário.

Os dados dos daemons Docker aninhados ficam em volumes do Docker do host e **não** entram no backup. Exporte bancos, volumes e dados de aplicações pelos procedimentos próprios dessas aplicações. Seus projetos também precisam de Git remoto ou cópia independente.

Alternativa sem criptografia: `backup ARQUIVO.tar.gz` e `restore ARQUIVO.tar.gz`. Esse pacote contém segredos legíveis; mantenha-o em armazenamento privado.

## Compartilhar somente o projeto

```bash
./bin/dev-ctl export-kit /tmp/dev-envs-publico.tar.gz
```

Esse comando não inclui suas contas nem definições reais. O pacote contém a pasta `dev-envs/`, pronta para ser extraída e configurada por outra pessoa. Ele também não leva histórico ou configuração Git.

Para publicar seu repositório no GitHub, revise primeiro o que será enviado:

```bash
git status --short
git add README.md GUIA-RAPIDO.md CONTRIBUTING.md LICENSE .gitignore .gitattributes \
  setup.sh config.example.json bin lib docker docs tests .github \
  envs/README.md envs/_template vault/README.md workspaces/README.md backups/README.md
git diff --cached --stat
git diff --cached
# Depois da revisão:
git commit -m "Initial public version"
# Crie um repositório vazio na sua conta e configure seu remoto:
git remote add origin <URL-DO-NOVO-REPOSITORIO>
git push -u origin main
```

Não publique um backup privado, mesmo criptografado, junto ao código público. A licença MIT permite reutilização conforme os termos do arquivo `LICENSE`.

## Remover dados locais

`down` e `remove-env` preservam dados. Para apagar um ambiente definitivamente, primeiro pare-o, salve seus dados e examine seu `compose.generated.json`. Se desejar apagar os volumes aninhados, execute `docker compose -p <nome-do-projeto> -f envs/<nome>/compose.generated.json down --volumes` **antes** de remover a definição. Isso destrói os dados dos volumes daquele projeto.

Remova manualmente o workspace, o estado e as ferramentas locais somente depois de conferir o backup. Perfis podem ser compartilhados por outros ambientes: confira `status --json` antes de apagar qualquer pasta do cofre. O projeto não oferece remoção automática de perfis para evitar apagar contas em uso por outro ambiente.

Os comandos são symlinks gerenciados em `~/.local/bin`; o registro fica em `~/.local/state/dev-envs/commands.json`. Para desativar o PATH no Bash, apague o bloco entre `# >>> dev-envs >>>` e `# <<< dev-envs <<<` em `~/.bashrc` e abra outro terminal. A cópia `.bashrc.dev-envs.bak` registra o arquivo anterior à primeira instalação de atalhos.

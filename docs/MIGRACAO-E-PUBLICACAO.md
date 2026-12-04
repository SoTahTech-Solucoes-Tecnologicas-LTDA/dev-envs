# Migração e publicação

## Projeto público e instalação pessoal

O repositório distribui código, exemplos e documentação. Exemplos não substituem a configuração da sua instalação; revise também caminhos e informações locais que você tenha acrescentado aos próprios guias antes de publicá-los. Sua instalação cria diretórios ignorados pelo Git:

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

Em uma cópia nova do código, antes de executar o setup (use uma pasta diferente da origem):

```bash
./bin/dev-ctl vault-decrypt /caminho/privado/minhas-contas.age
# Revise caminhos em envs/*/config.json: pastas externas podem ter mudado.
./setup.sh --start
```

A restauração conserva o namespace e o nome da imagem da origem. Em outro computador, o setup constrói essa imagem com o UID/GID do usuário atual. No mesmo daemon Docker, não execute a origem e a cópia restaurada ao mesmo tempo com o mesmo namespace: os nomes dos recursos colidem.

A restauração exige uma instalação sem ambientes e nenhum arquivo de destino já existente. O backup copia arquivos regulares de `.dev-envs`, `envs` e dos perfis em `vault`, com os filtros abaixo. Ele guarda o namespace, as associações de contas, as configurações e as chaves dedicadas que passarem por esses filtros; não é uma cópia completa nem uma seleção exclusiva de tokens.

| Conteúdo | Comportamento de `backup` / `vault-encrypt` |
| --- | --- |
| `workspaces/` e volumes Docker | Fora do pacote |
| `vault/shared`, `vault/_local`, `vault/_history` | Excluídos por inteiro |
| Links simbólicos | Excluídos; o conteúdo apontado não é seguido |
| `compose.generated.json`, READMEs públicos e template público | Excluídos; a configuração real de cada ambiente permanece |
| Caminhos com uma parte chamada `cache`, `.tmp`, `tmp`, `sessions`, `projects` ou `logs` | Excluídos |
| `history.jsonl`, `session_index.jsonl`, `.bash_history` e nomes terminados em `.sqlite`, `.sqlite-wal` ou `.sqlite-shm` | Excluídos |
| Outros arquivos regulares dos perfis | Incluídos; podem conter memórias, skills, plugins, históricos com outros nomes e bancos `.db` |

Por exemplo, `conversation_summaries.db` do agy pode entrar no pacote; a extensão `.db` não é excluída pelo filtro de SQLite. Configurações e credenciais de ferramentas migradas para `vault/shared/n8n-agent` ficam fora do backup. Copie esses dados separadamente se precisar deles.

Reinstale ferramentas/runtimes e skills compartilhados. O controlador regenera os arquivos Compose, e a inicialização dos containers recria os links de home gerenciados. Vínculos personalizados em `vault/shared/home-links.json` também precisam ser recuperados separadamente, porque a pasta compartilhada é excluída. Tokens podem expirar, ser revogados ou depender do keyring original; faça novo login se necessário.

`restore` aceita somente arquivos regulares nos diretórios permitidos e limita cada arquivo a 100 MiB. Um backup pode conter um arquivo maior que isso, mas a restauração o recusará; salve arquivos grandes por outro meio.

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

`remove-env` já remove `envs/<nome>` e `vault/_state/<nome>.env`, além dos atalhos desse ambiente quando a integração está habilitada. Ele preserva o workspace, `vault/_local/<nome>`, `vault/_history/<nome>`, os perfis e os volumes. Remova manualmente os dados preservados somente depois de conferir o backup. Perfis podem ser compartilhados por outros ambientes: confira `status --json` antes de apagar qualquer pasta do cofre. O projeto não oferece remoção automática de perfis para evitar apagar contas em uso por outro ambiente.

Os comandos são symlinks gerenciados em `~/.local/bin`; o registro fica em `~/.local/state/dev-envs/commands.json`. Para desativar o PATH no Bash, apague o bloco entre `# >>> dev-envs >>>` e `# <<< dev-envs <<<` em `~/.bashrc` e abra outro terminal. A cópia `.bashrc.dev-envs.bak` registra o arquivo anterior à primeira instalação de atalhos.

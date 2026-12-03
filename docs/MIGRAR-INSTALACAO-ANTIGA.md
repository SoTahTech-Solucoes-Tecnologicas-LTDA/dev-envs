# Migrar uma instalação anterior sem apagar a origem

O migrador atende ao layout anterior deste projeto: `envs/<ambiente>/.env`, arquivos Compose, `vault/` e `workspaces/`. A migração é explícita: ninguém recebe suas contas ao clonar o repositório público.

## Primeiro, conferir o plano

Na pasta da versão nova, execute uma única vez pelo caminho local do comando:

```bash
cd ~/dev-envs
./bin/dev-ctl migrate-legacy ~/Downloads/meu-kit-antigo
```

Sem `--apply`, o comando **somente mostra o plano**: ambientes, associação de perfis, workspaces, montagens externas e containers que pertencem à origem. Não copia credenciais, não instala atalhos e não para containers.

O destino precisa estar sem ambientes configurados e sem contas ou projetos locais. Se você já executou o setup, use uma cópia nova do código; o migrador recusa sobrescrever sua instalação existente. Ele precisa de Docker Compose para interpretar os arquivos antigos, mas não executa os `.env` como scripts shell.

## Executar quando estiver pronto

Feche os terminais e as CLIs dos ambientes antigos. Então rode:

```bash
./bin/dev-ctl migrate-legacy ~/Downloads/meu-kit-antigo \
  --apply --stop-source --start
source ~/.bashrc
```

`--stop-source` permite parar os containers antigos encontrados no plano, sem removê-los. Sem essa opção, a migração recusa copiar enquanto eles estiverem ativos. `--start` constrói a imagem e inicia os ambientes novos. Sem `--start`, você pode construir/iniciar depois com `dev-ctl build` e `dev-ctl up all`.

A operação copia contas, configurações de CLIs, ferramentas, skills, extensões e os workspaces da origem. Os projetos dentro desses workspaces ficam independentes. Os perfis de contas são mantidos como dados locais, ignorados pelo Git.

As portas são escolhidas novamente para evitar colisões, e os containers recebem o namespace da nova instalação. O migrador ajusta helpers Git, copia somente as chaves SSH referenciadas pelos perfis e configura os vínculos de ferramentas herdadas. Quando necessário, cria dentro do container um alias de caminho para o antigo home; isso preserva referências de configurações importadas sem fixar um nome de usuário no projeto público.

Pastas externas de `/ext` continuam apontando para as mesmas pastas reais do computador: são referências compartilhadas, não cópias. Workspaces personalizados fora de `workspaces/<ambiente>` precisam ser copiados/configurados separadamente; o migrador sinaliza esse caso antes de parar os containers.

**Volumes e dados de aplicações Docker não são copiados.** Os volumes antigos são preservados e os novos daemons começam com volumes próprios vazios. Bancos, volumes e aplicações importantes precisam de backup/restauração específicos antes de você considerar a migração desses serviços concluída. Containers que usam o Docker do host também continuam pertencendo ao host.

Os arquivos e containers antigos permanecem disponíveis para voltar à instalação anterior. Não use simultaneamente a mesma conta nas duas instalações: a renovação de tokens pelo provedor pode invalidar uma das sessões.

## Atalhos depois da migração

A instalação cria links em `~/.local/bin`, configura o PATH do Bash e guarda o `.bashrc` anterior em `~/.bashrc.dev-envs.bak`. O bloco antigo gerenciado pelo projeto é substituído; outras configurações do shell são preservadas. Nenhum programa existente fora do controle do instalador é sobrescrito.

```bash
dev-ctl status
dev-ctl default-env pessoal

dev-pessoal
code-pessoal
cli-status
cli-status --env trabalho
cli-login codex
cli-run codex outro-perfil codex login status
switch-cli codex outro-perfil
```

`dev-<nome>` e `code-<nome>` identificam **ambientes**; cada ambiente seleciona os perfis de suas CLIs. Os `cli-*` executados no host usam o ambiente padrão, ou o indicado por `--env NOME`. A variável `DEV_ENVS_ENV` também pode selecionar um ambiente para uma sessão. `dev-ctl default-env NOME` grava o padrão.

`use-cli` continua sendo uma função de shell dentro do container, porque precisa alterar a aba atual; um executável separado não consegue mudar as variáveis do shell pai. Para usar as contas no host diretamente, use `with-env AMBIENTE COMANDO`.

Novos ambientes criados com `dev-ctl new-env` recebem seus atalhos automaticamente depois que a instalação de comandos foi ativada. Para reparar links e PATH:

```bash
dev-ctl install-commands
source ~/.bashrc
```

Em instalações sem alterações no usuário, use `setup.sh --no-commands` ou `migrate-legacy ... --no-commands`.

## Voltar temporariamente à instalação anterior

Pare os novos ambientes antes de voltar a usar as mesmas contas:

```bash
dev-ctl down all
```

Os atalhos globais continuarão selecionando a instalação nova. Para a antiga, use explicitamente seu caminho `.../bin/dev-ctl` ou inicie os containers antigos preservados com `docker start <nomes-do-plano>`. O backup do `.bashrc` conserva a configuração de atalhos anterior; revise-o antes de restaurar, para não descartar alterações posteriores do seu shell.

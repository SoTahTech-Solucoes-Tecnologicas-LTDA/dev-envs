# Migrar uma instalação anterior sem apagar a origem

O migrador atende ao layout anterior deste projeto: `envs/<ambiente>/.env`, arquivos Compose, `vault/` e `workspaces/`. A migração é explícita: ninguém recebe suas contas ao clonar o repositório público.

## Primeiro, conferir o plano

Na pasta da versão nova, execute uma única vez pelo caminho local do comando:

```bash
cd ~/dev-envs
./bin/dev-ctl migrate-legacy ~/Downloads/meu-kit-antigo
```

Sem `--apply`, o comando **somente mostra o plano**: ambientes, associação de perfis, workspaces, montagens externas e containers que pertencem à origem. Não copia credenciais, não instala atalhos e não para containers.

O destino precisa estar sem ambientes configurados e sem contas ou projetos locais. A prévia pode ser consultada mesmo antes de limpar/preparar o destino; a recusa de sobrescrita acontece ao executar `--apply`. Se você já executou o setup, use uma cópia nova do código; o migrador recusa sobrescrever sua instalação existente. Ele precisa de Docker Compose para interpretar os arquivos antigos, mas não executa os `.env` como scripts shell.

## Executar quando estiver pronto

Feche os terminais e as CLIs dos ambientes antigos. Então rode:

```bash
./bin/dev-ctl migrate-legacy ~/Downloads/meu-kit-antigo \
  --apply --stop-source --start
source ~/.bashrc
```

`--stop-source` permite parar os containers antigos encontrados no plano, sem removê-los. Sem essa opção, a migração recusa copiar enquanto eles estiverem ativos. `--start` constrói a imagem e inicia os ambientes novos. Sem `--start`, você pode construir/iniciar depois com `dev-ctl build` e `dev-ctl up all`.

A operação copia contas, configurações de CLIs, ferramentas, skills, extensões e os workspaces da origem. Os projetos dentro desses workspaces ficam independentes. Os perfis de contas são mantidos como dados locais, ignorados pelo Git. Associações antigas de Gemini são lidas como `agy`, mas copiar os tokens do Gemini antigo não autentica o Antigravity: depois da migração, use `dev-ctl import-host agy PERFIL` ou `dev-ctl login agy PERFIL` e selecione o perfil. Veja [o guia do agy](ANTIGRAVITY.md).

As portas são escolhidas novamente para evitar colisões, e os containers recebem o namespace da nova instalação. O migrador ajusta helpers Git, copia somente as chaves SSH referenciadas pelos perfis e configura os vínculos de ferramentas herdadas. Como a versão nova não monta o `~/.ssh/config` do host, repositórios com aliases SSH no `remote` podem ser mapeados sem alterar os projetos usando `dev-ctl ssh-alias add PERFIL ALIAS` (veja [o guia de uso](GUIA-COMPLETO-DE-USO.md)). Quando o home do usuário que executa a migração tem o formato `/home/<usuário>`, configura um link de compatibilidade para ele dentro do container. Esse link ajuda a resolver caminhos da instalação anterior na mesma máquina, mas não adapta qualquer caminho absoluto nem garante que executáveis migrados sejam portáveis. Reinstale ferramentas com caminhos quebrados ou arquitetura incompatível.

Pastas externas de `/ext` continuam apontando para as mesmas pastas reais do computador: são referências compartilhadas, não cópias. Workspaces personalizados fora de `workspaces/<ambiente>` precisam ser copiados/configurados separadamente; o migrador sinaliza esse caso antes de parar os containers.

**Volumes e dados de aplicações Docker não são copiados.** Os volumes antigos são preservados e os novos daemons começam com volumes próprios vazios. Bancos, volumes e aplicações importantes precisam de backup/restauração específicos antes de você considerar a migração desses serviços concluída. Containers que usam o Docker do host também continuam pertencendo ao host.

Os arquivos e containers antigos permanecem disponíveis para voltar à instalação anterior. Não use simultaneamente a mesma conta nas duas instalações: a renovação de tokens pelo provedor pode invalidar uma das sessões.

## Atalhos depois da migração

A instalação cria links em `~/.local/bin`, configura o PATH do Bash e guarda o `.bashrc` anterior em `~/.bashrc.dev-envs.bak`. O bloco antigo gerenciado pelo projeto é substituído; outras configurações do shell são preservadas. Nenhum programa existente fora do controle do instalador é sobrescrito.

Nos exemplos abaixo, troque `pessoal` e `trabalho` pelos nomes que aparecerem no seu plano. O migrador escolhe `pessoal` como padrão quando esse ambiente existe; caso contrário, usa o primeiro descoberto. A opção `--default-env NOME` permite escolher outro.

```bash
dev-ctl status
dev-ctl default-env pessoal

dev-pessoal
code-pessoal
cli-status
cli-status --env trabalho
cli-login codex
dev-ctl profile add codex outro-perfil
dev-ctl login codex outro-perfil
cli-run codex outro-perfil codex login status
switch-cli codex outro-perfil
```

`dev-<nome>` e `code-<nome>` identificam **ambientes**; cada ambiente seleciona os perfis de suas CLIs. `cli-status`, `cli-login`, `cli-run` e `switch-cli` executados no host usam o ambiente padrão, ou o indicado por `--env NOME`. `cli-profile` gerencia o cofre compartilhado e `cli-update` atualiza a camada global; essas operações não ficam restritas ao ambiente selecionado. A variável `DEV_ENVS_ENV` também pode selecionar um ambiente para uma sessão. `dev-ctl default-env NOME` grava o padrão.

`use-cli` continua sendo uma função de shell dentro do container, porque precisa alterar a aba atual; um executável separado não consegue mudar as variáveis do shell pai. Para usar as contas Claude, Codex e GitHub com ferramentas já instaladas no host, use `with-env AMBIENTE COMANDO`. Para o agy, entre no ambiente com `dev-ctl enter AMBIENTE` e execute `agy` ali; o terminal interativo não aceita a seleção de conta por `with-env`.

Novos ambientes criados com `dev-ctl new-env` recebem seus atalhos automaticamente depois que a instalação de comandos foi ativada. Para reparar links e PATH:

```bash
dev-ctl install-commands
source ~/.bashrc
```

Para preparar uma instalação nova sem instalar atalhos no usuário, use `setup.sh --no-commands` ou `migrate-legacy ... --no-commands`. Para adiar também o build no setup, combine com `--no-build`.

## Voltar temporariamente à instalação anterior

Pare os novos ambientes antes de voltar a usar as mesmas contas:

```bash
dev-ctl down all
```

Os atalhos globais continuarão selecionando a instalação nova. Para a antiga, use explicitamente seu caminho `.../bin/dev-ctl` ou inicie os containers antigos preservados com `docker start <nomes-do-plano>`. O backup do `.bashrc` conserva a configuração de atalhos anterior; revise-o antes de restaurar, para não descartar alterações posteriores do seu shell.

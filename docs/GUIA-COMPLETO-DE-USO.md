# Guia completo de uso

## 1. Instalar e personalizar

Clone em uma pasta de sua escolha, geralmente `~/dev-envs`. O projeto precisa de Bash, Python 3.10+, Git e Docker Engine/Compose no Linux. O usuário precisa conseguir executar `docker info`. Não execute o setup com `sudo`: arquivos e imagem devem pertencer ao seu usuário.

```bash
./setup.sh --start
```

O assistente cria um ou mais ambientes. O nome deve começar com letra minúscula e conter apenas letras minúsculas, números e hífens, até 40 caracteres. Cada ambiente recebe inicialmente um perfil com o mesmo nome para cada CLI. Você pode mudar essa associação depois.

`--start` inicia todos os ambientes configurados, inclusive os que já existiam. Sem essa opção, o setup prepara os arquivos e constrói a imagem. `--no-build` evita o build e não inicia containers; é incompatível com `--start`. A instalação dos comandos no usuário continua habilitada por padrão.

Os comandos são instalados automaticamente em `~/.local/bin`, com PATH no Bash e backup do `.bashrc`. Abra outro terminal ou execute `source ~/.bashrc` para ativá-los. `--no-commands` evita a instalação final dos comandos; `--install-alias` continua aceito por compatibilidade.

Em uma instalação que já habilitou comandos, a criação de novos ambientes pode atualizar os links e o bloco do Bash mesmo com `--no-commands`; essa opção não desinstala nem desativa a integração existente.

Para automatizar, copie `config.example.json` para `config.local.json`, edite e use `./setup.sh --config config.local.json --start`. Os nomes/e-mails são opcionais; a identidade aplicada fica no perfil `gh` do cofre. O arquivo `config.local.json`, caso contenha esses dados, também é local e ignorado pelo Git. Repetir o setup não reaplica perfis, portas ou identidade do arquivo inicial a ambientes existentes. Ele pode reconstruir a imagem e reparar comandos, conforme as opções. Os nomes `all`, `default` e `help` são reservados para ambientes/perfis. Use `dev-ctl identity PERFIL "Nome" "email"` para atualizar a identidade Git.

## 2. Ambientes e contas são independentes

Um ambiente determina onde seus projetos e processos executam. Um perfil determina qual conta uma CLI usa. Você pode ter três ambientes usando uma mesma conta Codex e contas GitHub diferentes.

```bash
dev-ctl new-env cliente
dev-ctl new-env laboratorio cliente
dev-ctl profile add codex pesquisa
dev-ctl login codex pesquisa
dev-ctl switch laboratorio codex pesquisa
```

O segundo ambiente herda a associação atual dos perfis, sem copiar os tokens. A herança não monta os projetos do outro ambiente. `new-env` sem base cria perfis próprios. A existência de uma pasta de perfil não significa que o login está válido.

### Autenticação local e remota

Use `dev-ctl login CLI PERFIL [opções]` para autenticar a conta desejada no cofre. O controlador abre um container temporário com o cofre e o script de login da versão atual do projeto. O login padrão do Codex usa a rede do host para o callback OAuth em localhost. Os demais fluxos usam a rede bridge do Docker e funcionam em sessões SSH com acesso à internet. A execução temporária usa a imagem instalada e dispensa reinicializar os ambientes de desenvolvimento.

| CLI | Modos e opções |
| --- | --- |
| Codex | Sem opções: OAuth local (callback na porta 1455). `--device-auth` (alias `--code`): código por dispositivo. `--with-api-key` ou `--with-access-token`: entrada padrão. Escolha um modo por vez. |
| Claude | Login pela conta Claude (padrão ou `--claudeai`), Anthropic Console (`--console`), autenticação SSO (`--sso`) e preenchimento do e-mail (`--email EMAIL`). |
| GitHub CLI | Login interativo com código no navegador (ou `--web`), ou PAT via `--with-token`. Opções: `--hostname HOST` (padrão `github.com`), `--git-protocol https\|ssh` (padrão `https`) e `--scopes ESCOPO[,ESCOPO...]` para o fluxo OAuth. |
| Antigravity | Login interativo com URL e código colado no terminal, conforme a versão do CLI. Veja também [importação de uma conta agy do host](ANTIGRAVITY.md). |

Em uma sessão SSH, por exemplo:

```bash
dev-ctl login codex pesquisa --device-auth
dev-ctl login claude trabalho --console --email dev@example.com
dev-ctl login claude trabalho --sso
dev-ctl login gh trabalho --web --scopes repo,read:org
dev-ctl login gh trabalho --hostname git.example.com --git-protocol ssh
dev-ctl login agy pessoal
```

Para Codex, abra o endereço exibido e informe o código no navegador. A conta ou organização ChatGPT precisa permitir autenticação por dispositivo. Para Claude, abra a URL informada e cole o código quando o CLI solicitar. Para GitHub, escolha o fluxo pelo navegador e informe o código exibido. Para Antigravity, abra o link e cole o código de autorização ou a URL completa da página de retorno no terminal. Os fluxos manuais foram observados em Claude 2.1.337 e agy 1.5.25.

O login padrão do Codex pressupõe que o navegador alcance o localhost do host. Caso o navegador esteja em outra máquina, prefira `--device-auth`.

Para os modos por credencial, passe o valor exclusivamente pela entrada padrão, por pipe ou arquivo protegido. O Docker mantém o stdin aberto sem alocar um pseudo-terminal nesses modos.

```bash
printenv OPENAI_API_KEY | dev-ctl login codex pesquisa --with-api-key
printenv CODEX_ACCESS_TOKEN | dev-ctl login codex pesquisa --with-access-token
printenv GH_TOKEN | dev-ctl login gh trabalho --with-token
dev-ctl login gh trabalho --with-token < token.txt
```

Os exemplos usam credenciais existentes nas variáveis de ambiente ou em um arquivo privado. API keys do Codex usam cobrança da API. O `--with-token` do GitHub CLI 2.45 aceita um PAT clássico com os escopos `repo`, `read:org` e `gist`. As opções `--scopes` e `--web` são exclusivas do fluxo OAuth. O login gh mantém o token em arquivo no cofre (`--insecure-storage`) e configura o helper Git para o hostname escolhido. No fluxo SSH, as chaves oferecidas ou geradas pelo gh pertencem ao perfil selecionado. Também é possível manter suas chaves dedicadas via `dev-ctl ssh-key`.

No host, `cli-login [--env AMBIENTE] CLI [PERFIL] [opções]` aceita as mesmas opções. Se omitir o perfil, usa o perfil ativo do ambiente selecionado:

```bash
cli-login --env trabalho codex --device-auth
cli-login gh trabalho --web
```

Consulte `dev-ctl login CLI --help` ou `cli-login CLI --help` para as opções de cada CLI. Dentro de um ambiente com os scripts atualizados, `cli-login` também aceita esses modos e o Codex usa autenticação por dispositivo por padrão. Logins e renovações continuam sujeitos às regras de cada provedor.

Referências: [autenticação do Codex](https://developers.openai.com/codex/auth/), [Claude Code CLI](https://code.claude.com/docs/en/cli-reference), [gh auth login](https://cli.github.com/manual/gh_auth_login) e [autenticação do Antigravity](https://antigravity.google/docs/install/).

## 3. Três formas de selecionar contas

- `cli-run codex pesquisa codex login status`: contexto de um comando, sem mudar o terminal ou o padrão.
- `use-cli codex pesquisa`: contexto da aba Bash atual; `use-cli reset` volta aos padrões.
- `switch-cli codex pesquisa`: padrão persistente do container. No host, use `dev-ctl switch laboratorio codex pesquisa`.

A troca persistente altera os links do diretório pessoal e o estado em `vault/_state`. Novos processos usam essa seleção; CLIs e extensões já abertas podem ter credenciais em memória e precisam ser reabertas/recarregadas. `use-cli` prevalece sobre o padrão enquanto seu override estiver ativo. Não altere uma mesma conta simultaneamente em sessões de login diferentes: tokens OAuth podem ser rotacionados pelo provedor.

O padrão está registrado em `envs/<ambiente>/config.json` e pode ser sobrescrito pelo estado em `vault/_state/<ambiente>.env`. Uma edição manual no JSON não prevalece sobre um estado já salvo. `dev-ctl switch` mantém os dois registros coerentes; `switch-cli` dentro do container altera o link e o estado, sem editar o JSON do host.

O controlador lê JSON e o arquivo de estado como dados. Esses arquivos não executam comandos shell. `dev-ctl status --json` oferece descoberta estruturada e não cria pastas nem importa contas. O campo `running` verifica se o container de desenvolvimento está em execução; não valida o daemon Docker aninhado, o login ou a disponibilidade dos modelos. `cli-status` aponta os perfis e a presença dos arquivos de login, sem verificar a validade das sessões.

Para o **agy**, a troca de conta é persistente: use `dev-ctl switch AMBIENTE agy PERFIL` e reabra o CLI. A seleção temporária de outro perfil e `with-env AMBIENTE agy` não são suportadas pelo terminal interativo atual. Consulte [autenticação e importação do Antigravity](ANTIGRAVITY.md).

## 4. Git e GitHub

Cada perfil `gh` possui seu `.gitconfig` e a autenticação do GitHub CLI:

```bash
dev-ctl login gh trabalho
dev-ctl identity trabalho "Seu Nome" "voce@empresa.example"
dev-ctl run trabalho git clone https://github.com/organizacao/repositorio.git
```

HTTPS é o caminho inicial: o Git usa o helper do `gh` selecionado. O token do GitHub CLI é gravado no cofre, com permissões restritas do usuário. O projeto não configura confiança irrestrita em todos os repositórios com `safe.directory=*`.

SSH é opcional. Copie explicitamente uma chave **dedicada** que você já cadastrou na conta correspondente:

```bash
dev-ctl ssh-key trabalho ~/.ssh/id_ed25519_trabalho
```

Ela será armazenada como `vault/ssh/trabalho/id_ed25519`; o arquivo `.pub`, se existir, também será copiado. O nome de armazenamento é fixo, mas o conteúdo da chave não é convertido. A instalação não monta nem importa toda a pasta `~/.ssh`, e o cliente SSH é invocado com `-F /dev/null` para selecionar apenas a chave do perfil, ignorando o agente e qualquer `~/.ssh/config` do host. A primeira conexão exige verificar a chave do servidor. Chaves com senha continuam exigindo desbloqueio interativo; este projeto não encaminha seu agente SSH.

### Aliases SSH do computador (`~/.ssh/config` e `insteadOf`)

Se os seus repositórios no computador usam aliases SSH de conta no `remote` (por exemplo `git@github-trabalho:organizacao/repositorio.git` definido no `~/.ssh/config` do host), esses aliases **não existem** dentro dos containers nem no `with-env`, porque o `~/.ssh/config` do host não é montado e `-F /dev/null` o ignoraria.

Como os diretórios de projetos em `workspaces/` e `/ext/` são compartilhados diretamente com o computador — é **o mesmo `.git` dentro e fora do container** —, alterar o `remote` do repositório para `git@github.com:...` ou `https://...` pode quebrar a seleção de chave SSH quando você rodar `git` normalmente fora do container.

Para manter o `remote` original intacto no repositório e ainda usar a chave certa do perfil dentro do container e no `with-env`, configure um mapeamento `url.<destino>.insteadOf` no `.gitconfig` do perfil `gh`:

```bash
# Mapeia git@github-trabalho: -> git@github.com: (e ssh://git@github-trabalho/ -> ssh://git@github.com/)
dev-ctl ssh-alias add trabalho github-trabalho

# Exemplo com outro servidor Git (GitLab) ou prefixo personalizado:
dev-ctl ssh-alias add trabalho gitlab-empresa gitlab.com
dev-ctl ssh-alias add trabalho git@custom-alias: git@git.empresa.example:

# Alternativa sem chave SSH em vault/ssh: reescreve o alias para HTTPS usando o helper do gh
dev-ctl ssh-alias add trabalho github-trabalho https://github.com/

# Consultar e remover mapeamentos:
dev-ctl ssh-alias list
dev-ctl ssh-alias list trabalho
dev-ctl ssh-alias remove trabalho github-trabalho
```

Esse mapeamento fica gravado apenas em `vault/gh/<perfil>/.gitconfig`, não altera o `.git/config` dos seus projetos e passa a valer imediatamente para comandos `git` (`clone`, `fetch`, `pull`, `push`) dentro dos containers que usam aquele perfil e no `with-env`. Fora do `dev-envs`, no terminal comum do host, o Git continua lendo seu `~/.gitconfig` e `~/.ssh/config` normalmente.

Observação sobre comandos do `gh` CLI: o `insteadOf` é aplicado pelo `git`, não pelo comando `gh`. Dentro do container, subcomandos como `gh pr` ou `gh repo view` leem o `remote` bruto de `.git/config`; em repositórios cujo `remote` usa um alias SSH do host, informe `-R organizacao/repositorio` quando executar esses subcomandos do `gh`.

Configuração local de um repositório (`.git/config`) pode prevalecer sobre a identidade global. Confira `git config --show-origin user.email` antes de commits importantes. A mesma regra de precedência se aplica quando você executa fora do Docker.

## 5. Projetos e pastas externas

Os arquivos em `workspaces/trabalho` correspondem diretamente a `/workspace` no container. Você pode editá-los pelo gerenciador de arquivos do computador ou pelo editor conectado. Não há cópia intermediária.

Sem um caminho explícito, `enter` e `code` tentam abrir o diretório atual do host quando ele pertence ao workspace, a `/transfer` ou a uma montagem do ambiente. Fora dessas pastas, abrem `/workspace`. Use `dev-ctl code trabalho --root` para forçar a raiz. Um caminho externo explícito que não esteja montado causa erro.

```bash
dev-ctl enter trabalho meu-app
dev-ctl code trabalho meu-app
```

Se o nome de projeto ainda não existir, a pasta será criada no workspace. Para trabalhar em uma pasta existente fora dele:

```bash
dev-ctl mount trabalho ~/projetos/app app
cd ~/projetos/app
/caminho/do/dev-envs/bin/dev-ctl code trabalho .
```

A montagem será persistida em `envs/trabalho/config.json`, aparece em `/ext/app` e será aplicada também ao daemon Docker do ambiente. Espaços e caracteres `$` no caminho são preservados. O caminho passado ao editor pode ser `.` em uma pasta montada, um caminho absoluto ou `/ext/app/subpasta`. Se a pasta externa não estiver montada, o comando explica como montá-la.

`unmount trabalho app` remove a montagem sem apagar os arquivos. Aplicar ou remover montagens pode recriar os containers e desconectar sessões abertas; salve seu trabalho antes. Evite montar uma pasta maior do que o projeto precisa. Todos os ambientes veem `workspaces/_transfer` como `/transfer`; use essa pasta apenas para dados que deseja compartilhar.

## 6. VS Code

Instale VS Code e Dev Containers no host. `dev-ctl code trabalho` conecta ao container e abre a pasta resolvida conforme a seção de projetos, com `/workspace` como alternativa. O VS Code Server é instalado pela extensão na primeira conexão. Um processo em segundo plano instala as extensões `openai.chatgpt` e `anthropic.claude-code`; a primeira execução precisa de rede.

Use `dev-extensions` dentro do container para reparar a instalação e **Developer: Reload Window** no editor para recarregar. O log fica em `vault/_local/trabalho/vscode-extensions.log`. A pasta de extensões é compartilhada, enquanto o estado do servidor é por ambiente. O projeto instala somente as extensões Claude Code e Codex; a extensão do Antigravity deve ser instalada separadamente, se desejada. `DEV_AUTO_EXTENSIONS=false` no ambiente do container desativa a instalação automática. O login das extensões pode ter particularidades próprias; valide a conta exibida na interface antes de usá-las.

## 7. Pacotes, runtimes e skills

O host só precisa das dependências do controlador. Node, Python e CLIs de desenvolvimento ficam na imagem.

```bash
dev-pkg status
dev-pkg global npm install typescript
dev-pkg global pnpm add tsx
dev-pkg global uv install ruff
dev-pkg trabalho local npm install eslint
dev-pkg trabalho local pnpm add prettier
dev-pkg trabalho local uv install black
dev-pkg trabalho node lts
dev-pkg trabalho node reset
dev-pkg trabalho python 3.12
```

Global significa `vault/shared`, disponível em todos os ambientes desta instalação. Local significa `vault/_local/<ambiente>`, persistente e exclusivo daquele ambiente. O wrapper no host executa o gerenciador dentro de um container e pode iniciá-lo se necessário. Sem um nome de ambiente, `dev-pkg` escolhe o primeiro ambiente em execução, em ordem alfabética, ou o primeiro configurado se nenhum estiver rodando. Essa escolha não usa `default-env` nem `DEV_ENVS_ENV`. Operações `local`, `node` e `python` exigem o nome do ambiente no host; `dev-pkg trabalho status` permite inspecionar um ambiente específico.

O PATH de shells e de comandos executados pelo controlador prioriza binários locais, npm local, Node local, Cargo local, binários compartilhados, npm compartilhado e depois as ferramentas da imagem. Uma instalação local pode esconder uma atualização global. Chamadas diretas a `docker exec` sem shell não carregam os ajustes de Node/npm/Cargo locais; prefira `dev-ctl run` para esses comandos. O runtime Node local entra no PATH de novos shells/comandos. Python adicional é instalado pelo uv; escolha-o no projeto com `uv venv --python 3.12`.

Os caches de `uv`, `pip` e `npm` são direcionados para `vault/shared/cache` (com `UV_LINK_MODE=copy` para evitar avisos entre montagens diferentes), evitando duplicação entre ambientes e crescimento da camada gravável dos containers; esses caches são excluídos de backups privados e da exportação pública. Se você instalar Rust dentro de um ambiente, `CARGO_HOME` e `RUSTUP_HOME` apontam para `vault/_local/<ambiente>/cargo` e `rustup`, sem ocupar espaço quando não usados.

Pacotes `apt` instalados manualmente desaparecem ao recriar containers. Para persistir sua seleção, altere o Dockerfile e reconstrua. Binários e runtimes do host não são copiados para o container; isso evita dependência da arquitetura e de caminhos da máquina anterior.

Para compartilhar skills compatíveis, coloque cada pasta em `vault/shared/skills/<nome>` e execute `dev-pkg sync-skills`. A sincronização cria links para perfis Claude e Codex já existentes e também é executada na inicialização dos containers; a descoberta de skills ainda depende da versão de cada ferramenta. Pastas gravadas diretamente no `$HOME` do container fora de `/vault/` (como `~/.agents/skills` ou `~/.copilot/skills`) ficam na camada gravável e desaparecem ao recriar o container.

Plugins, MCPs e servidores adicionais são configurados pelo usuário em seus perfis (`vault/claude/<perfil>/`, `vault/codex/<perfil>/config.toml` e `vault/agy/<perfil>/.gemini/config/mcp_config.json`) ou nos arquivos de cada projeto. Nenhum servidor externo vem autenticado. No Codex, lembre-se de que configurações de projeto (`.codex/config.toml`) só são carregadas quando o caminho exato usado naquele ambiente (`/workspace/...` ou `/ext/...` dentro do container, separado do caminho do host usado por `with-env`) está marcado como `trust_level = "trusted"` no `config.toml` do perfil.

O [guia do n8n-agent](N8N-AGENT-ATUALIZACAO.md) explica versões, tags, instalação compartilhada, configuração de MCPs por cliente e testes do código local antes de publicar.

## 8. Docker dentro do ambiente

Cada ambiente tem um daemon DinD próprio. Execute dentro dele:

```bash
docker ps
docker compose up -d
```

Imagens, containers, redes e volumes desse daemon não aparecem no Docker do host ou nos outros ambientes. `/workspace`, `/transfer` e `/ext` têm os mesmos caminhos no cliente e no daemon, permitindo bind mounts no Docker aninhado. Outros caminhos do container, como `/home/vscode`, não são montados automaticamente no daemon.

Cada ambiente publica seis portas locais, mapeadas para `3000-3005`, e uma porta web para `8080`. Veja os números em `envs/<nome>/config.json`. Para uma aplicação acessível pelo computador:

- Processo direto no ambiente: escute em `0.0.0.0:3000`.
- Container aninhado: publique `3000:3000` no seu Compose e escute em `0.0.0.0` dentro dele.
- No navegador do host, use `http://localhost:<port_start>`.

As portas ficam vinculadas a `127.0.0.1` no host. Portas UDP e faixas adicionais exigem adaptar `compose_model()` no controlador. As portas livres são verificadas na criação, mas outra aplicação ainda pode ocupá-las antes da subida; nesse caso, mude a configuração e tente novamente.

O Compose aloca a rede automaticamente. Se sua VPN/LAN conflitar, defina uma sub-rede livre no campo `subnet`, pare o ambiente e suba novamente. Nenhuma faixa é livre em todas as redes. O projeto não executa `docker network prune` no host.

### Limite de cache DinD, diagnóstico (`disk`) e limpeza (`prune`)

Por padrão, cada sidecar DinD é configurado com coleta automática de lixo (*garbage collection*) do BuildKit via `/etc/docker/daemon.json`, mantendo até `10GB` de cache de build (removendo antes entradas sem uso há mais de 7 dias). Você pode ajustar esse limite por ambiente com `docker_build_cache_limit` em `envs/<nome>/config.json` (por exemplo `"20GB"`, `"512MB"` ou `"off"` para desativar) e aplicar com `dev-ctl up <nome>`. O sidecar também define `DOCKER_HOST=unix:///run/dev-docker/docker.sock` para consultas diretas.

Para acompanhar e limpar espaço em disco sem reiniciar ambientes em execução:

```bash
dev-ctl disk                        # Partição do host, vault, workspaces e daemons DinD
dev-ctl disk --deep                 # Inclui tamanho gravável (/tmp, home) e Docker do host
dev-ctl disk --json                 # Saída estruturada, sem efeitos colaterais

dev-ctl prune --dry-run             # Mostra as ações sem apagar nada
dev-ctl prune                       # Limpa build cache, imagens <none> no DinD, caches e /tmp inativo (>48h)
dev-ctl prune --safe-auto           # Preset não-destrutivo sem confirmação (ideal para automação)
dev-ctl prune trabalho --tmp --tmp-max-age 24h    # Limpa apenas /tmp inativo e sem FDs abertos
dev-ctl prune trabalho --reserved-space 5GB
dev-ctl prune trabalho --vscode-cache             # Limpa extensionsCache e bin/* antigos do VS Code
dev-ctl prune trabalho --anonymous-volumes --yes  # Remove só volumes anônimos (64 hex) dangling no DinD
dev-ctl prune --anonymous-volumes --host --yes    # Inclui volumes anônimos (64 hex) dangling no host
dev-ctl prune --agent-data --older-than 30d --yes # Remove agy.*.old, releases Codex e sessões >30d
dev-ctl prune trabalho --stopped-containers --yes
dev-ctl prune trabalho --all --volumes --yes   # Inclui imagens nomeadas sem uso e volumes
dev-ctl prune --host                # Limpa imagens órfãs no Docker do host (use --volumes com cuidado)

dev-ctl autoprune status            # Estado do monitoramento periódico (padrão: notify)
dev-ctl autoprune enable            # Grava e ativa dev-envs-autoprune.timer (--user, a cada 6h)
dev-ctl autoprune mode safe         # Limpeza automática não destrutiva (notify | safe | off)
dev-ctl autoprune run               # Executa verificação (ou limpeza em safe) imediatamente
```

Detalhes das opções de limpeza segura e retenção:

- `--safe-auto`: preset seguro para automação sem prompt de confirmação. Executa `--dind` (aplicando `docker_build_cache_limit` do ambiente como `--reserved-space`, salvo se `--reserved-space` for informado ou o limite for `"off"`), `--caches`, `--tmp` (inativos acima de `--tmp-max-age`, padrão `48h`), limpeza de `vault/_local/<ambiente>/vscode-server/extensionsCache/*`, remoção de binários órfãos `vault/shared/bin/agy.*.old` e remoção de releases antigas em `vault/codex/*/packages/app-server-daemon/releases/*` (preservando `current` ou a mais recente). Nunca toca volumes nomeados, containers parados ou imagens nomeadas.
- `--tmp` e `--tmp-max-age` (padrão `48h`; `0`/`off` desativa no boot): executam `dev-tmp-clean` dentro dos containers ativos, removendo apenas entradas antigas em `/tmp` sem descritores abertos em `/proc/*/fd`, `cwd` ou `/proc/net/unix` e protegendo sockets/IPC (`.X11-unix`, `dbus-*`, `ssh-*`, `tmux-*`, `vscode-ipc-*`). Também roda na inicialização do container (`DEV_TMP_CLEAN_AGE_HOURS=72`).
- `--anonymous-volumes`: remove **apenas** volumes sem vínculo (`dangling=true`) cujo nome tenha exatamente 64 caracteres hexadecimais minúsculos (`^[0-9a-f]{64}$`, volumes anônimos do Docker) no DinD — e também no host quando combinado com `--host`. Volumes nomeados nunca são removidos. Exige confirmação (ou `--yes`/`--dry-run`).
- `--vscode-cache`: limpa `vault/_local/<ambiente>/vscode-server/extensionsCache/*` e remove diretórios antigos de commit em `vault/_local/<ambiente>/vscode-server/bin/*`, preservando sempre a versão mais recente (por `mtime`) e qualquer versão em uso por um processo ativo `code-server`/`node` quando o container estiver rodando. Não remove `extensions/` nem extensões instaladas.
- `--agent-data` e `--older-than` (aceita dias como `30d` ou `30`, padrão `30`): remove `vault/shared/bin/agy.*.old` e releases antigas de `vault/codex/*/packages/app-server-daemon/releases/*` (preservando `current` ou a mais recente), além de podar arquivos de sessão mais antigos que `--older-than` dias em `vault/claude/*/projects/` (somente `.jsonl` e pastas de subagentes/sessões vazias) e `vault/codex/*/sessions/` (esta parte de retenção exige confirmação ou `--yes`/`--dry-run`). Credenciais, configurações e dados críticos (`.credentials.json`, `auth.json`, `.claude.json`, `config.toml`, `settings.json`, `hosts.yml`, `.gitconfig`, `skills/` e `memories/`) **nunca** são removidos.

Por segurança, `dev-ctl prune` **não** remove imagens nomeadas sem uso, containers parados, volumes (nomeados ou anônimos) nem históricos de sessões sem flags explícitas (`--all`, `--stopped-containers`, `--volumes`, `--anonymous-volumes`, `--agent-data`) e confirmação, e preserva arquivos em `/tmp` abertos por processos ativos ou recentes. Quando quiser zerar completamente a camada gravável de um container específico (como pacotes `apt` manuais), use `dev-ctl restart AMBIENTE` após encerrar processos ativos ali.

Além disso, `dev-ctl status` (sem `--json`), `enter` e `up` fazem uma checagem rápida somente leitura no sistema de arquivos (`shutil.disk_usage`) e emitem um aviso no `stderr` quando o espaço livre cai abaixo de `disk_warn_free_gb` (padrão `20` GB) ou o uso atinge `disk_warn_used_percent` (padrão `85`%) — ambos configuráveis em `.dev-envs/settings.json`. O modo `autoprune` (`auto_prune_mode`, padrão `notify`) grava o relatório em `vault/_state/disk.json` (excluído de backups privados) usando o lock `vault/_state/prune.lock`; no modo `safe`, executa somente limpezas não destrutivas (`image prune -f`, `builder prune -af --reserved-space` no DinD, caches `uv`/`npm`/`pnpm`, `dev-tmp-clean --max-age-hours 48`, arquivos `agy.*.old` e `extensionsCache`), sem nunca tocar volumes nomeados, containers parados ou workspaces.

## 9. Atualizar e remover

São três operações diferentes:

```bash
# Verificar atualizações de todo o ecossistema sem efeitos colaterais (CLIs, gh, git, uv/Python, pnpm/pnpx, npm, pipx, cargo).
dev-ctl update --check
dev-ctl update --check --json

# Aplicar todas as atualizações na camada persistente (usa container efêmero --rm sem subir DinD se os ambientes estiverem parados).
dev-ctl update
dev-ctl update --target clis,gh,uv,pnpm

# Controlar a atualização automática periódica (padrão: auto; use notify para apenas avisar, ou off para desligar).
dev-ctl autoupdate status
dev-ctl autoupdate enable
dev-ctl autoupdate mode notify
dev-ctl autoupdate mode auto

# Atalho clássico somente para Claude, Codex e agy na camada compartilhada.
dev-ctl update-cli all
dev-ctl update-cli agy

# Construir a imagem com o código atual de docker/.
dev-ctl build
# Aplicar a imagem e a configuração aos ambientes.
dev-ctl up all
```

`dev-ctl update` verifica e atualiza CLIs de IA (`claude`, `codex`, `agy`), binários portáveis (`gh` e `uv`/`uvx` diretamente em `vault/shared/bin`, sem exigir rebuild da imagem), tools Python (`uv tool upgrade --all`, runtimes Python gerenciados pelo `uv` e `pipx`), pacotes globais/locais de `npm` e `pnpm`/`pnpx`, e crates `cargo` quando presentes, além de detectar sombreamento (*shadowing*) em `vault/_local/<ambiente>/` e gravar o relatório em `vault/_state/updates.json` (excluído de backups privados). Quando todos os containers estão parados, ele executa um container efêmero `--rm` sem iniciar o daemon DinD.

`build --no-cache` refaz as etapas da imagem, sem recriar containers; use `up` depois. Isso não substitui ferramentas persistidas em `vault/shared` ou `vault/_local`. Para controlar versões, ajuste tanto a imagem quanto as camadas persistentes. O agy instalado na imagem usa o canal estável do instalador e não possui argumento de versão no Dockerfile atual. A opção Docker `--pull` pode ser passada ao build para buscar novamente as imagens base.

`down` remove containers e rede, preservando volumes Docker e arquivos. `remove-env` pede confirmação, para o ambiente e remove sua definição; preserva workspace, perfis, ferramentas locais, histórico de Bash e volumes. O estado `vault/_state/<ambiente>.env` é removido junto da definição. A remoção definitiva de dados é manual e está descrita em [migração e publicação](MIGRACAO-E-PUBLICACAO.md).

## 10. Comandos diretamente no host

O setup instala `dev-ctl`, `dev-status`, `dev-pkg`, `with-env`, `cli-status`, `cli-login`, `cli-run`, `cli-profile`, `cli-update`, `switch-cli`, `dev-extensions`, `dev-<ambiente>` e `code-<ambiente>`. Os links resolvem a pasta real da instalação, inclusive quando ela contém espaços. Não substituem arquivos ou programas de terceiros.

A seleção de ambiente depende do comando:

| Comando no host | Seleção e alcance |
| --- | --- |
| `cli-status`, `cli-login`, `cli-run`, `switch-cli`, `dev-extensions` | `--env NOME` no início, depois `DEV_ENVS_ENV`, depois `default-env`, depois o primeiro ambiente configurado |
| `cli-profile` | Perfis compartilhados do cofre; não há uma lista exclusiva por ambiente |
| `cli-update` / `dev-ctl update-cli` | Ferramentas compartilhadas; executor escolhido automaticamente entre ambientes em execução/configurados |
| `dev-pkg` | Nome do ambiente antes da operação; sem nome, escolha automática descrita na seção de pacotes |
| `dev-<nome>` / `code-<nome>` | Ambiente fixado no nome do comando |

`--env` é reconhecido no início dos wrappers, não como opção geral de `dev-ctl`. Em `cli-update` e `cli-profile`, ele não restringe a operação ao ambiente indicado. `cli-login` usa o ambiente para descobrir o perfil quando ele é omitido e executa a autenticação em um container temporário. `use-cli` é uma função dentro do container e altera somente sua aba Bash; use `with-env` para um contexto no host.

`dev-ctl run AMBIENTE COMANDO ...` não aloca TTY nem mantém stdin interativo. Use-o para versões, consultas e automações. Para o terminal interativo do agy e outras CLIs, use `dev-ctl enter AMBIENTE` e execute a ferramenta ali. No host, `cli-run` aloca terminal quando a própria chamada está em um terminal interativo.

A criação e remoção de ambientes atualizam os comandos instalados. `dev-ctl install-commands` pode ser usado para reparo. A migração da estrutura antiga está no [guia específico](MIGRAR-INSTALACAO-ANTIGA.md).

### Integrar aplicativos gráficos do host via `with-env` (ex.: Blender MCP)

Ferramentas gráficas executadas no computador (como o Blender com servidor MCP em `localhost:9876`) escutam no loopback do host, fora da rede em ponte dos containers. Para usar o Claude Code com o perfil de um ambiente acessando diretamente o `localhost` do computador, execute no host via `with-env`:

```bash
# Exemplo com o servidor oficial do Blender Lab (Blender 5.1+):
uv tool install --from "git+https://projects.blender.org/lab/blender_mcp.git#subdirectory=mcp" blender-mcp
with-env trabalho claude mcp add -s user blender -- "$HOME/.local/bin/blender-mcp"
with-env trabalho claude
```

Observações:

- Se quiser habilitar o servidor apenas em um projeto específico em vez do perfil inteiro, omita `-s user` e execute `claude mcp add` dentro da pasta desse projeto.
- Como o executável fica em `~/.local/bin/` no host, o MCP configurado assim funciona ao rodar `with-env AMBIENTE claude` no host; dentro dos containers esse binário não existirá, a menos que também seja instalado ali.
- Em instalações Flatpak do Blender (`org.blender.Blender`), um wrapper `~/.local/bin/blender` (`exec flatpak run org.blender.Blender "$@"`) garante que operações em segundo plano do `blender-mcp` encontrem o comando `blender`.

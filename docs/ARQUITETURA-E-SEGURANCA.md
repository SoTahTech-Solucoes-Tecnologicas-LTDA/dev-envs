# Arquitetura e segurança

## Componentes

`setup.sh` e os comandos de `bin/` são entradas Bash curtas. `lib/dev_envs.py` controla a instalação no host com a biblioteca padrão do Python. JSON é usado para configuração, nomes, caminhos, portas e perfis; o controlador principal não exige dependências Python adicionais. A importação opcional do keyring agy usa `uv` e `secretstorage`, conforme descrito adiante.

Cada ambiente é um projeto Compose com dois serviços:

| Serviço | Responsabilidade | Persistência |
| --- | --- | --- |
| `dev` | Terminal, editor, CLIs, cliente Docker e ferramentas | Workspaces e cofre montados do host |
| `docker` | Daemon Docker-in-Docker exclusivo | Volumes próprios para dados e socket |

O serviço `dev` usa a rede do serviço `docker` e acessa seu daemon por um socket Unix interno. O socket `/var/run/docker.sock` do host não é montado. O daemon aninhado define `DOCKER_HOST` para o socket interno, grava `/etc/docker/daemon.json` com política padrão de coleta de lixo do BuildKit (`docker_build_cache_limit`, padrão `10GB`) e não publica API TCP. As portas das aplicações são publicadas no serviço `docker`, somente no loopback do host.

O nome do projeto/container inclui um namespace local persistente, evitando colisões com outras instalações. Ele é guardado em `.dev-envs/settings.json`; mover a pasta preservando esse arquivo conserva os nomes. Não use simultaneamente duas cópias desse arquivo com o mesmo namespace no mesmo daemon. Para instalações independentes, execute o setup separadamente ou escolha `--namespace` na primeira execução.

O build ajusta UID/GID do usuário `vscode` aos do usuário do host. Uma imagem local é compartilhada entre os ambientes da instalação. A configuração gerada passa o mesmo usuário aos containers, evitando presumir UID 1000. O controlador precisa rodar com um usuário comum, sem `sudo`.

## Seleção de perfis

Os links de `/home/vscode/.claude`, `.codex`, `.gemini`, `.config/gh`, `.gitconfig` e `.ssh` apontam para os perfis selecionados no cofre. O entrypoint inicializa apenas os perfis configurados, respeitando seleções persistidas em `vault/_state/<ambiente>.env`.

A seleção temporária usa variáveis de ambiente. A persistente atualiza links e estado. Dentro do container, `switch-cli` usa lock para serializar trocas e grava o estado por arquivo temporário e substituição atômica. Com o container parado, `dev-ctl switch` escreve o arquivo de estado diretamente no host e atualiza o JSON de configuração. O estado aceita apenas as quatro associações conhecidas e nomes válidos, nunca comandos executáveis.

O agy usa o link `.gemini` do perfil `vault/agy/<perfil>` e armazenamento nativo em arquivo (`AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`). Seu terminal interativo exige seleção persistente; overrides temporários de outro perfil são recusados. A importação explícita do agy pode ler somente a credencial correspondente no keyring Linux do host. Veja [os detalhes](ANTIGRAVITY.md).

CLIs e extensões já abertas podem manter uma sessão em memória; uma mudança de link não encerra nem reautentica esses processos. Feche e reabra a ferramenta quando mudar de conta.

## O que é compartilhado

O cofre inteiro é montado no serviço de desenvolvimento. Portanto, qualquer programa rodando ali pode ler **todas as contas desta instalação**, as ferramentas globais e os históricos persistidos no cofre. A seleção de conta evita misturas operacionais, mas não constitui controle de acesso entre perfis.

`/transfer` é compartilhado entre ambientes. Skills, binários globais e extensões são compartilhados e devem ser tratados como código executável confiável. Workspaces e montagens `/ext` são graváveis: editar/apagar dentro do container afeta diretamente os arquivos no computador.

Para separar contas de diferentes níveis de confiança, use instalações e cofres separados; para executar código hostil, considere uma VM com dados e credenciais limitados.

## Privilégios e limites

DinD requer `privileged: true` nesta implementação. O container de desenvolvimento pode controlar esse daemon privilegiado. Isso amplia a capacidade de afetar o host; containers não são uma fronteira suficiente contra código hostil. A documentação do [Docker descreve o acesso ampliado concedido por `--privileged`](https://docs.docker.com/engine/containers/run/#runtime-privilege-and-linux-capabilities).

O usuário também precisa ter acesso ao daemon Docker do host para gerenciar os ambientes. Não execute esse projeto em um servidor compartilhado sem avaliar esse modelo de permissões. A separação de redes e volumes serve à organização do trabalho e à prevenção de colisões.

## Credenciais e SSH

Não há importação nem sincronização automática com o host. `import-host CLI PERFIL` copia somente as credenciais reconhecidas: Claude (`.credentials.json`), Codex (`auth.json`) e GitHub (`hosts.yml`) dos diretórios padrão do host; para agy, copia o token nativo ou lê a entrada específica do keyring Linux, com `uv` e a dependência opcional `secretstorage`. Não copia plugins, memórias, instruções ou referências a projetos. Importações não sobrescrevem arquivos existentes. Outros mecanismos de keyring e escopos não reconhecidos pelo importador podem exigir novo login.

No host, `with-env` usa CLIs já instaladas e mantém o diretório atual. Para Claude, Codex e GitHub, ele remove overrides comuns de tokens/API keys para que não prevaleçam silenciosamente sobre os perfis escolhidos. O comando direto `with-env AMBIENTE agy` é recusado; um shell aberto por `with-env` também não seleciona o perfil agy do ambiente. Isso não oferece isolamento do sistema de arquivos nem garante o comportamento de toda configuração externa possível. Git local e configurações específicas de projeto ainda podem prevalecer.

As chaves SSH são adicionadas explicitamente e separadas por perfil. O projeto não monta `~/.ssh` do host, não encaminha agente, invoca `ssh` com `-F /dev/null` (ignorando arquivos `ssh_config`) e não desabilita a verificação do servidor. Quando repositórios compartilhados com o host utilizam aliases SSH no `remote` (como `git@github-trabalho:...`), `dev-ctl ssh-alias` grava regras `url.<destino>.insteadOf` somente no `vault/gh/<perfil>/.gitconfig` do respectivo perfil: isso preserva o `.git/config` dos projetos fora do container sem expor `~/.ssh/config` e sem misturar aliases entre perfis. O GitHub CLI usa armazenamento em arquivo dentro do cofre para portabilidade; isso é um segredo em disco, não um keyring criptografado. Permissões restritas e backups criptografados são importantes.

## Publicação e backups

`.gitignore` ignora todos os dados locais, sem exceção para backups criptografados. Não use `git add -f` nessas pastas. Um arquivo já rastreado não deixa de ser público ao ser adicionado ao `.gitignore`.

`export-kit` usa uma lista de pastas e arquivos públicos e exclui `.git`, ambientes reais, cofre, projetos e backups. Use-o para distribuir o código. Ainda revise suas próprias alterações de código/documentação antes de publicar: o comando não detecta todo segredo que uma pessoa possa ter colocado dentro de um arquivo fonte.

`backup` copia arquivos dos perfis com filtros, incluindo credenciais, configurações e possivelmente memórias, plugins ou bancos `.db`; trata-se de um arquivo privado com permissão `600`. Ele exclui `vault/shared`, `vault/_local`, `vault/_history`, links simbólicos e determinados nomes de sessões/caches, além de não incluir workspaces nem volumes Docker. O filtro não elimina todo histórico nem todo banco SQLite. Veja [a tabela de inclusão e exclusão](MIGRACAO-E-PUBLICACAO.md). `vault-encrypt` usa `age` com senha e arquivo temporário em diretório privado. A restauração valida os caminhos, recusa links, travessia de diretórios, entradas repetidas e sobrescrita de arquivos existentes. Restaure somente backups seus e confiáveis em uma instalação vazia.

## Rede e referências

O Compose escolhe a rede por padrão; um campo `subnet` opcional permite adequar a implantação à LAN/VPN. Consulte a [documentação de redes Compose](https://docs.docker.com/compose/how-tos/networking/). Não existe uma faixa privada universalmente livre.

O uv é incluído pela imagem oficial, conforme o [guia de integração do uv com Docker](https://docs.astral.sh/uv/guides/integration/docker/). Imagens e pacotes de terceiros são baixados durante o build. O Dockerfile permite fixar versões npm de Claude e Codex pelos argumentos de build. O agy usa o instalador nativo estável, sem argumento de versão nesta implementação. Para reproduzir exatamente um build, fixe também o artefato do agy, as demais dependências e as tags/digests das imagens base.

## Comandos instalados e importação explícita

O setup cria symlinks gerenciados em `~/.local/bin` e registra seus alvos em `~/.local/state/dev-envs/commands.json`. A instalação é por usuário, sem sudo; existe a opção `--no-commands`. O launcher resolve os links antes de localizar o controlador. Programas não gerenciados causam erro em vez de serem sobrescritos.

O migrador antigo lê os modelos Compose como dados e só copia quando recebe `--apply`. Contas e projetos ficam nas pastas locais ignoradas pelo Git. A opção explícita `--stop-source` para os containers da origem sem removê-los. Montagens externas são compartilhadas; os dados dos daemons Docker não entram na cópia. Vínculos opcionais de ferramentas importadas ficam em `vault/shared/home-links.json`, limitados ao home do container e a origens dentro do cofre. O alias de home para compatibilidade é configurado apenas nas definições locais migradas.

# dev-envs

Ambientes de desenvolvimento em Docker com múltiplas contas de Claude Code, OpenAI Codex, Antigravity CLI e GitHub CLI. Cada ambiente tem seu workspace, ferramentas locais, histórico de terminal e daemon Docker. Os perfis de contas podem ser exclusivos ou compartilhados entre ambientes.

Crie `pessoal`, `trabalho`, `cliente` ou os nomes que fizerem sentido. Nenhuma conta, chave SSH ou configuração de máquina acompanha o repositório.

## Instalação rápida

Requisitos no computador: **Linux, Bash, Python 3.10+, Git, Docker Engine e plugin Docker Compose**. O Docker deve funcionar com seu usuário, sem `sudo`. Para o editor, VS Code com a extensão **Dev Containers** é opcional. A primeira construção baixa imagens e pacotes e pode levar vários minutos.

```bash
git clone <URL-DESTE-REPOSITORIO> ~/dev-envs
cd ~/dev-envs
./setup.sh --start
source ~/.bashrc
```

O assistente pergunta os nomes dos ambientes e, opcionalmente, o nome/e-mail para commits. Cria os perfis vazios, ajusta UID/GID ao usuário atual, constrói a imagem e inicia os ambientes. Faça login somente nas ferramentas que você utilizar:

```bash
dev-ctl login claude pessoal
dev-ctl login codex pessoal
dev-ctl login agy pessoal
dev-ctl login gh pessoal
dev-ctl enter pessoal
```

A pasta pode ficar em qualquer caminho gravável, normalmente dentro de `~`, inclusive com espaços. Não depende do nome do usuário nem da distribuição Linux. O suporte validado inicialmente é Linux x86_64 com Docker Engine local; WSL2 com Engine no Linux é uma alternativa a validar. macOS, Windows nativo, Docker remoto e Docker rootless não são alvos validados desta versão.

Instale os pré-requisitos pelas instruções oficiais: [Docker Engine](https://docs.docker.com/engine/install/), [Compose](https://docs.docker.com/compose/install/linux/) e [Dev Containers](https://code.visualstudio.com/docs/devcontainers/containers).

## Configuração por arquivo

```bash
cp config.example.json config.local.json
# Edite os nomes, perfis e identidades em config.local.json.
./setup.sh --config config.local.json --start
```

O arquivo local é ignorado pelo Git. Sem interação, também é possível configurar diretamente:

```bash
./setup.sh --env pessoal --env trabalho --git-name "Seu Nome" --git-email "voce@example.com" --start
```

Use `--no-build` para preparar os arquivos sem construir a imagem nem iniciar containers. O setup ainda instala os comandos do usuário e configura o Bash por padrão; em uma instalação nova, acrescente `--no-commands` para evitar essa etapa. `--no-build` não pode ser combinado com `--start`.

Repetir o setup mantém as definições dos ambientes existentes e suas contas; novas opções de perfis, portas e identidade no arquivo inicial não atualizam esses ambientes. Para editar um ambiente existente, use os comandos de perfil/montagem ou seu `envs/<nome>/config.json`. Depois de editar portas ou montagens manualmente, execute `dev-ctl up NOME` para aplicar. A seleção persistida em `vault/_state` prevalece sobre os perfis do JSON: use `dev-ctl switch` para trocar a conta.

## Comandos do dia a dia

| Ação | No computador |
| --- | --- |
| Ver ambientes e perfis selecionados | `dev-ctl status` |
| Subir/parar todos | `dev-ctl up all` / `dev-ctl down all` |
| Terminal de um ambiente | `dev-ctl enter trabalho` |
| VS Code no workspace | `dev-ctl code trabalho` |
| Criar ambiente com contas próprias | `dev-ctl new-env cliente` |
| Criar ambiente usando contas de outro | `dev-ctl new-env projeto trabalho` |
| Criar outro perfil de conta | `dev-ctl profile add codex pesquisa` |
| Selecionar perfil de forma persistente | `dev-ctl switch trabalho codex pesquisa` |
| Mapear alias SSH do host no perfil Git | `dev-ctl ssh-alias add trabalho github-trabalho` |
| Montar pasta do computador | `dev-ctl mount trabalho ~/projetos/meu-app app` |
| Abrir a pasta montada | `dev-ctl code trabalho /ext/app` |
| Usar as contas no host | `with-env trabalho gh auth status` |
| Verificar/atualizar todas as ferramentas | `dev-ctl update --check` / `dev-ctl update` |
| Configurar modo de auto-update | `dev-ctl autoupdate status` (`mode auto\|notify\|off`) |
| Inspecionar uso de disco | `dev-ctl disk` (`--deep`, `--json`) |
| Limpar cache DinD e caches | `dev-ctl prune` (`--dry-run`) |
| Ver todos os comandos | `dev-ctl help` |

Dentro do container: `cli-status`, `cli-login`, `cli-run`, `switch-cli`, `use-cli`, `proj` e `dev-pkg`. A seleção persistente vale para novos processos; sessões de CLI já abertas precisam ser encerradas e reabertas. O agy exige seleção persistente para trocar de conta; veja [suas particularidades](docs/ANTIGRAVITY.md).

`enter` e `code` usam a pasta atual quando ela pertence ao workspace ou a uma montagem do ambiente; fora delas, abrem `/workspace`. Use `dev-ctl code trabalho --root` para abrir a raiz explicitamente. `dev-ctl run` executa comandos sem terminal interativo; para conversar com uma CLI, entre com `dev-ctl enter trabalho`.

O setup instala os comandos automaticamente em `~/.local/bin`. Abra outro terminal ou execute `source ~/.bashrc`; depois use `dev-ctl`, `dev-<ambiente>`, `code-<ambiente>`, `dev-pkg`, `with-env` e os `cli-*` diretamente, de qualquer pasta.

```bash
dev-ctl default-env trabalho
cli-status                         # Usa trabalho.
cli-status --env pessoal            # Escolha para esta consulta.
dev-trabalho
code-trabalho
```

`cli-status`, `cli-login`, `cli-run`, `switch-cli` e `dev-extensions` usam o ambiente selecionado. `cli-profile` gerencia os perfis do cofre; `cli-update` atualiza ferramentas compartilhadas, escolhendo automaticamente um ambiente para executar. `dev-pkg` tem seleção própria: informe o ambiente para operações locais.

`code-<nome>` e `dev-<nome>` identificam ambientes, que por sua vez selecionam os perfis de conta. Novos ambientes recebem seus comandos automaticamente. `dev-ctl install-commands` repara os links. Use `--no-commands` no setup se quiser preparar somente a instalação local, sem editar seu shell. A configuração anterior do Bash é salva em `~/.bashrc.dev-envs.bak`.

Já usa a versão anterior? O [guia de migração sem apagar a origem](docs/MIGRAR-INSTALACAO-ANTIGA.md) mostra como conferir o plano e depois copiar suas contas e projetos.

## O que está incluído

- Node.js 22, npm, pnpm/pnpx, Python do Ubuntu, uv/uvx, Git, GitHub CLI, cliente Docker e Compose.
- Claude Code, Codex e Antigravity CLI instalados na imagem, sem logins prévios.
- Ferramentas globais em `vault/shared`; ferramentas locais por ambiente em `vault/_local`.
- Caches compartilhados de `uv`, `pip` e `npm` em `vault/shared/cache` e controle automático de *build cache* nos daemons DinD (`docker_build_cache_limit`, padrão `10GB`), além de `dev-ctl disk` e `dev-ctl prune`.
- Integração com VS Code Server e instalação automática das extensões de Claude Code e Codex quando o servidor fica disponível. A extensão do Antigravity não é instalada pelo projeto.
- Pastas de projetos persistentes e uma pasta de transferência compartilhada.
- Backups privados, criptografia opcional com `age` e exportação pública do código.

Ferramentas adicionais e MCPs podem ser instalados por cada usuário; não são importados do computador automaticamente. Claude e Codex usam os argumentos `CLAUDE_VERSION` e `CODEX_VERSION` do build, por padrão `latest`; o agy usa o instalador nativo estável e a imagem uv usa `latest`. Para reproduzir uma imagem, fixe as versões e digests das bases e pacotes e também o artefato do agy: o Dockerfile atual não oferece um argumento de versão para esse instalador.

Após alterar a imagem ou os scripts em `docker/`, use `dev-ctl build` e depois `dev-ctl up all`. Construir não substitui os containers em execução. As ferramentas persistidas no cofre podem prevalecer sobre as versões da imagem.

## MCPs, skills e configurações dos clientes

- **Configurações por perfil ficam isoladas em `vault/`**: `vault/claude/<perfil>/`, `vault/codex/<perfil>/config.toml` e `vault/agy/<perfil>/.gemini/config/mcp_config.json` não são copiados do host. Ao alterar arquivos de configuração ou atualizar ferramentas, abra uma nova sessão (ou recarregue o MCP) para refletir a mudança.
- **Codex e caminhos do container (`trust_level = "trusted"`)**: o Codex só carrega `.codex/config.toml` de um projeto se o caminho exato da pasta estiver marcado como confiável no `config.toml` do perfil (`vault/codex/<perfil>/config.toml`). Caminhos confiados no host (`/home/...`) não valem dentro do container (`/workspace/...` e `/ext/...`); quem usa o mesmo perfil com `with-env` no host e dentro do container precisa confiar ambos os caminhos.
- **Claude Code**: projetos com `.mcp.json` ficam aguardando aprovação na primeira execução interativa (`Pending approval` em `claude mcp list`). Regras de proteção de arquivos sensíveis (`settings.json`) são configuradas por perfil em `vault/claude/<perfil>/settings.json`.
- **Antigravity (`agy`)**: lê MCPs globais em `vault/agy/<perfil>/.gemini/config/mcp_config.json` (e `settings.json`).
- **Skills persistentes vs. camada efêmera do container**: `vault/shared/skills/<nome>/` + `dev-pkg sync-skills` cria links persistentes em todos os perfis Claude e Codex. Já diretórios de usuário fora de `/vault/` (como `~/.agents/skills` e `~/.copilot/skills`) ficam na camada gravável do container e são perdidos se o container for recriado.
- **Store e `stdin` com `dev-ctl run`**: `vault/shared/home-links.json` pode ligar caminhos comuns (como `.config/n8n-agent` e `.n8n-agent`) para `vault/shared/` entre containers, mantendo um store separado do host. Como `dev-ctl run` executa `docker exec` sem `-i`, comandos que leem dados por `stdin` devem usar `docker exec -i <container> ...` ou rodar em `dev-ctl enter`.

Detalhes de pacotes, migração de store e configuração por cliente em [atualização e MCP do n8n-agent](docs/N8N-AGENT-ATUALIZACAO.md) e no [guia completo](docs/GUIA-COMPLETO-DE-USO.md#7-pacotes-runtimes-e-skills).

## Dados e limites do isolamento

`vault/`, ambientes gerados, `workspaces/` e `backups/` são locais e ignorados pelo Git. A publicação contém apenas código, exemplos e documentação. `export-kit` gera um pacote **público sem contas**; `backup` gera um pacote **privado com credenciais**.

Cada ambiente enxerga o cofre inteiro e a pasta de transferência. DinD usa um container privilegiado e compartilha o kernel do computador; não constitui uma barreira para executar código hostil. Pastas montadas são graváveis. `with-env` executa diretamente com as permissões do usuário do host. Consulte os [limites de segurança](docs/ARQUITETURA-E-SEGURANCA.md).

## Documentação e contribuição

- [Antigravity CLI: contas, importação e atualização](docs/ANTIGRAVITY.md)
- [n8n-agent: publicar versões, testar e atualizar](docs/N8N-AGENT-ATUALIZACAO.md)
- [Guia rápido](GUIA-RAPIDO.md)
- [Guia completo](docs/GUIA-COMPLETO-DE-USO.md)
- [Arquitetura e segurança](docs/ARQUITETURA-E-SEGURANCA.md)
- [Migração e publicação](docs/MIGRACAO-E-PUBLICACAO.md)
- [Migrar a instalação anterior](docs/MIGRAR-INSTALACAO-ANTIGA.md)
- [Como contribuir e testar](CONTRIBUTING.md)
- [Resultados e limites da validação](docs/VALIDACAO.md)

Licença [MIT](LICENSE).

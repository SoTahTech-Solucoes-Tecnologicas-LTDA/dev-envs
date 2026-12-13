# Publicar, testar e atualizar o n8n-agent

Este guia trata do pacote `n8n-agent-mcp`, que fornece os comandos `n8n-agent` e `n8n-agent-mcp`. O dev-envs instala ferramentas Python com `uv`, em ambientes próprios; não é necessário reconstruir a imagem Docker para atualizar este pacote.

## Situação encontrada nesta instalação

Em 3 de dezembro de 2026, a camada compartilhada contém `n8n-agent-tools` versão `0.1.0`, instalado de um ZIP local da instalação anterior. Seu código novo está em:

```text
/home/htasso/Downloads/sotahtech/github-organizacao/apis-e-mcps/n8n-agent-mcp/
```

O `pyproject.toml` desse código declara `name = "n8n-agent-mcp"` e `version = "0.1.0"`. O nome do pacote mudou, embora os dois comandos continuem iguais. Portanto, `upgrade n8n-agent-tools` não muda a origem para o GitHub nem migra para o nome novo. Este guia não executa a atualização nem publica o repositório.

## Preparar uma versão no repositório de origem

Os comandos desta seção são executados no host, na pasta do n8n-agent:

```bash
cd /home/htasso/Downloads/sotahtech/github-organizacao/apis-e-mcps/n8n-agent-mcp
```

1. Atualize `version` em `pyproject.toml`. Por exemplo, use `0.2.0` para uma nova versão com funcionalidades. Use `0.1.1` para correções compatíveis ou `1.0.0` quando assumir uma interface estável. Não reutilize uma versão/tag já publicada.
2. Atualize as instruções e notas de mudanças do n8n-agent. Se alterar dependências ou metadados do projeto, atualize e revise `uv.lock` com `uv lock`.
3. Valide e construa o pacote:

```bash
uv sync --group dev
uv run --group dev pytest
uv build
```

`uv build` gera os arquivos em `dist/`. Uma instalação pelo GitHub constrói o pacote a partir do código; não depende de anexar esses arquivos a uma GitHub Release nem de publicar no PyPI.

Revise e faça commit dos arquivos da versão. Em seguida, publique a branch e a tag. Exemplo para `0.2.0`, depois de confirmar o commit e o remote:

```bash
git status --short
git remote -v
git push origin HEAD
git tag -a v0.2.0 -m 'n8n-agent-mcp 0.2.0'
git push origin v0.2.0
```

A tag `v0.2.0` deve apontar para o commit cujo `pyproject.toml` contém `0.2.0`. Criar uma Release no GitHub é opcional e serve para apresentar as notas e os artefatos. Publicar apenas uma branch não cria uma versão numerada automaticamente.

O remote local pode usar um alias SSH específico da sua máquina. Como o repositório agora é privado, você pode instalar via **SSH** usando o alias configurado com `dev-ctl ssh-alias add` (ou no `~/.ssh/config` do host), no formato `git+ssh://git@<alias-ssh>/...` (exemplo: `github-pessoal`). **Atenção:** aliases SSH não funcionam com `https://` — use sempre `ssh://git@`. Para HTTPS, autentique o GitHub no ambiente que fará a instalação.

## Testar o código local antes de publicar

No host, na pasta do dev-envs, crie um ambiente de teste e monte somente o repositório:

```bash
dev-ctl new-env n8n-teste pessoal
dev-ctl mount n8n-teste \
  /home/htasso/Downloads/sotahtech/github-organizacao/apis-e-mcps/n8n-agent-mcp \
  n8n-agent-src
dev-ctl up n8n-teste
dev-pkg n8n-teste local uv install --force --reinstall /ext/n8n-agent-src
dev-ctl run n8n-teste n8n-agent --help
```

A instalação local fica em `vault/_local/n8n-teste`, prevalecendo sobre a ferramenta compartilhada nesse ambiente. Os outros ambientes continuam com a versão compartilhada. Repita o `install --force --reinstall` depois de editar o código: essa instalação não é editável.

`new-env n8n-teste pessoal` compartilha os perfis de conta do ambiente pessoal; ele tem workspace e ferramentas locais próprios. Use um projeto n8n de teste para conferir operações que alteram workflows.

Para testar um artefato de `uv build`, substitua `/ext/n8n-agent-src` pelo caminho do arquivo `.whl` em `/ext/n8n-agent-src/dist/`.

## Instalar uma versão publicada em todos os ambientes

Execute no host. Substitua `v0.2.0` pela tag que você realmente publicou:

```bash
# Via SSH usando alias do ~/.ssh/config (ex.: github-pessoal) no container pessoal:
dev-ctl run pessoal dev-pkg global uv install --force --reinstall --refresh \
  'git+ssh://git@github-pessoal/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@main'

# Ou por tag específica:
dev-ctl run pessoal dev-pkg global uv install --force --reinstall --refresh \
  'git+ssh://git@github-pessoal/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@v0.2.0'

# Alternativa via HTTPS (exige autenticação GitHub configurada no ambiente):
dev-pkg global uv install --force --reinstall --refresh \
  'git+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@v0.2.0'
```

- `global` seleciona `vault/shared/uv/tools` e os executáveis em `vault/shared/bin`.
- `--force` permite substituir os executáveis de mesmo nome do pacote antigo.
- `--reinstall` refaz a instalação mesmo quando os metadados indicam a mesma versão.
- `--refresh` atualiza as informações em cache da origem.
- `@v0.2.0` fixa a tag. Também é possível usar um SHA completo para fixar o commit.

A primeira migração pode deixar `n8n-agent-tools` listado junto do novo pacote, porque eles têm nomes diferentes. Primeiro valide a instalação nova e confira o destino dos executáveis. Depois, remova o pacote antigo e reaplique a instalação da tag: isso também repara links que o desinstalador antigo eventualmente remova.

```bash
dev-pkg global uv list
dev-ctl run pessoal readlink -f /vault/shared/bin/n8n-agent
dev-ctl run pessoal n8n-agent --help

# Somente após validar que o novo pacote está instalado:
dev-pkg global uv uninstall n8n-agent-tools
dev-ctl run pessoal dev-pkg global uv install --force --reinstall --refresh \
  'git+ssh://git@github-pessoal/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@v0.2.0'
```

As configurações persistidas em `.config/n8n-agent` e `.n8n-agent` ficam fora dos ambientes Python da ferramenta. Preserve esses diretórios; não remova o cofre para atualizar o pacote. Se eles apontarem para `vault/shared/n8n-agent`, faça uma cópia privada separada: `dev-ctl backup` e `vault-encrypt` excluem toda a pasta `vault/shared`. Uma versão que alterar o formato desses dados pode exigir uma migração própria.

## Acompanhar a branch ou atualizar para a próxima tag

Para buscar o estado atual da branch padrão do GitHub:

```bash
dev-ctl run pessoal dev-pkg global uv install --force --reinstall --refresh \
  'git+ssh://git@github-pessoal/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@main'
```

Isso é útil em desenvolvimento, mas o código instalado pode mudar a cada execução. Para uso diário, prefira a tag. Ao publicar a próxima versão, repita a instalação com a nova tag. Não confie em `upgrade` para sair de uma tag fixa: informe a referência nova explicitamente.

Para voltar a uma versão anterior, repita o mesmo comando de instalação com a tag anterior, desde que ela seja compatível com os dados persistidos.

## Conferir qual versão está sendo executada

```bash
dev-pkg global uv list
dev-ctl run pessoal bash -lc 'command -v n8n-agent; readlink -f "$(command -v n8n-agent)"; n8n-agent --help'
```

O CLI atual não anuncia um comando `--version`; confira a versão do pacote com `uv tool list`. O registro `uv-receipt.toml` dentro do diretório da ferramenta registra a origem da instalação.

Uma instalação local tem prioridade no PATH. Confira também:

```bash
dev-ctl run pessoal bash -lc 'uv tool list'
```

Se houver uma instalação local do pacote novo, remova-a com `dev-pkg pessoal local uv uninstall n8n-agent-mcp` para voltar à compartilhada. Um link local herdado pode já apontar para `/vault/shared/bin`; confira `readlink -f` antes de decidir que existe uma instalação duplicada.

Feche e reabra os clientes/agentes que mantêm o servidor MCP em execução. Atualizar os arquivos não reinicia um processo MCP já aberto. Faça a atualização compartilhada fora de operações ativas da ferramenta.

## Configurar MCPs, skills e store nos ambientes

### Store compartilhado e entrada por `stdin`

- `vault/shared/home-links.json` mapeia `.config/n8n-agent` para `/vault/shared/n8n-agent/config` e `.n8n-agent` para `/vault/shared/n8n-agent/home`. Esse store é separado do `~/.config/n8n-agent` do computador: após atualizar o `n8n-agent-mcp`, rode `project migrate --apply --include-personal-store` também dentro dos containers (sobre `/workspace` e `/ext/...`) para migrar e vincular os registros do store do `dev-envs` (o diretório deve ficar com permissão `0700` e o `credentials.json` com `0600`).
- `dev-ctl run` executa `docker exec` sem `-i` (sem `stdin`). Para comandos que leem segredos por `stdin` (como `project credentials ... set --api-key-stdin`), execute dentro de `dev-ctl enter` ou use `docker exec -i`:

```bash
printf '%s' "$CHAVE_N8N" | docker exec -i dev-envs-<id>-<ambiente> \
  n8n-agent project credentials --root /workspace/meu-projeto set --instance NOME --host URL --api-key-stdin --no-link
```

### Codex (`vault/codex/<perfil>/config.toml`)

- O Codex ignora `.codex/config.toml` de um projeto enquanto a pasta exata não tiver `trust_level = "trusted"` no `config.toml` do perfil ativo.
- Caminhos confiados no host (`/home/usuario/...`) não servem dentro dos containers, porque lá o projeto é acessado por `/workspace/...` ou `/ext/...`. Confie também os caminhos de dentro do container em `vault/codex/<perfil>/config.toml` (e mantenha os caminhos do host se usar o mesmo perfil via `with-env`). Perfis diferentes (como `asimov-ensino`, `sotahtech` e `pessoal`) mantêm `config.toml` independentes.

### Claude Code (`vault/claude/<perfil>/`)

- Projetos com `.mcp.json` aparecem em `claude mcp list` como `Pending approval` até você aprovar o servidor na primeira execução interativa de `claude` na pasta.
- Para impedir leitura/edição de segredos pelo agente (`--protect-secrets`), rode dentro do container (ou informando `CLAUDE_CONFIG_DIR=/vault/claude/<perfil>`):

```bash
dev-ctl run asimov bash -lc \
  'CLAUDE_CONFIG_DIR=/vault/claude/asimov n8n-agent project register --root /workspace/meu-projeto --client claude --scope user --components none --protect-secrets --apply'
```

Executando dentro do container, o comando resolve o link `~/.config/n8n-agent` -> `/vault/shared/n8n-agent/config` e inclui os dois caminhos em `permissions.deny` e `sandbox.filesystem.denyRead`.

### Antigravity (`agy`) e skills compartilhadas

- O `agy` usa o perfil selecionado em `vault/agy/<perfil>/.gemini/`. Servidores MCP globais ficam em `config/mcp_config.json` (e `settings.json`) dentro desse diretório, e skills em `skills/`. Configurações do `~/.gemini/` do host não são herdadas automaticamente.
- Para compartilhar skills entre perfis Claude e Codex de forma persistente, coloque a pasta em `vault/shared/skills/n8n-agent/` e rode `dev-pkg sync-skills`. Registros feitos diretamente em `~/.agents/skills/` ou `~/.copilot/skills/` ficam na camada gravável do container e precisam ser reaplicados se o container for recriado.

## Comandos dentro do container

O wrapper `dev-pkg` existe tanto no host quanto no container. Dentro do container, não inclua o nome do ambiente:

```bash
dev-pkg global uv list
dev-pkg local uv list
dev-pkg global uv install --force --reinstall --refresh \
  'git+ssh://git@github-pessoal/SoTahTech-Solucoes-Tecnologicas-LTDA/n8n-agent-kit.git@v0.2.0'
```

`dev-ctl update-cli all` atualiza as ferramentas de IA incluídas no projeto; não atualiza o n8n-agent. `dev-ctl build` também não substitui as ferramentas persistidas no cofre.

Referências: [ferramentas no uv](https://docs.astral.sh/uv/guides/tools/), [instalação de ferramentas](https://docs.astral.sh/uv/reference/cli/#uv-tool-install) e [versionamento semântico](https://semver.org/lang/pt-BR/).

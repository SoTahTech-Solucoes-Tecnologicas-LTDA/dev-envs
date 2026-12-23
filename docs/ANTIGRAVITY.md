# Antigravity CLI (agy)

O projeto usa `agy` no lugar do antigo Gemini CLI. A imagem instala o binário nativo pelo [instalador oficial](https://antigravity.google/docs/getting-started?tab=cli), fora de `~/.local`, porque essa pasta é montada do cofre durante a inicialização. O pacote npm antigo não é instalado.

## Conta e persistência

```bash
dev-ctl profile add agy pessoal
dev-ctl login agy pessoal
dev-ctl switch pessoal agy pessoal
dev-ctl run pessoal agy --version
dev-ctl enter pessoal
# Dentro do ambiente:
agy
```

O login usa `agy acp --gemini-dir CAMINHO --login`, a entrada de autenticação do próprio CLI, com um caminho explícito para o perfil. No agy 1.5.25, o terminal exibe um link de autorização que pode ser aberto em outra máquina. Após autorizar a conta, copie o código de autorização ou a URL completa da página de retorno e cole no prompt do terminal remoto. O container de login usa a rede bridge do Docker. Esse fluxo dispensa um callback local.

Para uma sessão SSH, rode `dev-ctl login agy pessoal` normalmente ou `cli-login agy pessoal` no host. O agy usa o próprio fluxo interativo. Se sua versão do agy não oferecer o prompt manual, autentique no host Linux e use a [importação de conta](#importar-uma-conta-já-conectada-no-linux).

Os exemplos pressupõem que o ambiente `pessoal` já existe. `profile add` cria um perfil vazio no cofre, não um ambiente; use `new-env` para criar o ambiente se necessário.

Cada perfil fica em `vault/agy/<perfil>/.gemini`. O nome interno `.gemini` continua sendo utilizado pelo Antigravity, incluindo `antigravity-cli/settings.json`, `antigravity-cli/antigravity-oauth-token` e `config/mcp_config.json`. Não renomeie esses arquivos para `.agy`.

A imagem define `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`. Assim, o CLI usa seu armazenamento nativo em arquivo no perfil, sem depender de D-Bus/Secret Service. A credencial é privada, fica no cofre ignorado pelo Git e é incluída em backups privados. `cli-status` apenas indica se o arquivo existe; para verificar a sessão, use `agy usage --json` dentro do ambiente.

A seleção persistente troca o link `~/.gemini` para o perfil escolhido. O terminal interativo do agy 1.5.23 não oferece um override de diretório equivalente ao dos outros CLIs. Portanto:

- Use `dev-ctl switch AMBIENTE agy PERFIL` ou `switch-cli agy PERFIL` e reabra o agy para trocar de conta.
- `use-cli agy PERFIL` e `cli-run agy PERFIL ...` recusam um perfil diferente do link ativo, em vez de iniciar silenciosamente a conta errada.
- `with-env AMBIENTE agy` não é suportado. Para uso interativo, execute `dev-ctl enter AMBIENTE` e depois `agy`; `dev-ctl run` não aloca terminal interativo. Para consultas, use por exemplo `dev-ctl run AMBIENTE agy usage --json`. Um shell aberto por `with-env` também não redireciona a conta do agy instalado no host.

## Importar uma conta já conectada no Linux

Execute no host em uma sessão com o keyring desbloqueado:

```bash
dev-ctl import-host agy host
dev-ctl switch pessoal agy host
```

Essa importação exige `uv` no host. O controlador executa `lib/import_agy.py` com a dependência opcional `secretstorage` em um ambiente do uv. Ele copia o arquivo nativo de token, se presente, ou lê a entrada Antigravity do keyring da sessão Linux. Não importa histórico, MCPs, plugins nem outras senhas. Não sobrescreve uma credencial de destino existente e não altera o login do host.

O importador reconhece a entrada `service=gemini`, `username=antigravity` observada no agy 1.5.23. Se a versão do provedor mudar o armazenamento ou a conta estiver em outro escopo, prefira um novo `dev-ctl login agy PERFIL`.

Para compartilhar a mesma conta entre ambientes, selecione o mesmo perfil, evitando manter cópias do mesmo refresh token. Logins e renovações simultâneos no host e nos containers continuam sujeitos à rotação de tokens do provedor; se a sessão deixar de funcionar, faça login novamente no perfil.

## Atualizar

```bash
dev-ctl update-cli agy
# ou todos os CLIs de IA:
dev-ctl update-cli all
```

O atualizador prepara uma cópia gravável em `vault/shared/bin/agy` e executa `agy update`. Essa camada compartilhada prevalece sobre o binário da imagem. Atualizações automáticas em segundo plano ficam desativadas por padrão (`AGY_CLI_DISABLE_AUTO_UPDATE=true`); a atualização explícita habilita o atualizador para essa execução.

Reconstruir a imagem atualiza a base da instalação, mas uma cópia compartilhada mais antiga continua tendo precedência. Use `update-cli agy` para atualizar essa cópia.

## Instalações anteriores

O controlador ainda lê a antiga chave `gemini` dos arquivos de configuração e `GEMINI_PROFILE` dos arquivos de estado como associações de `agy`, para permitir a transição. Os comandos públicos aceitam apenas `agy`. Os tokens do Gemini CLI antigo não são tratados como login Antigravity: importe a conta agy do host ou faça um novo login.

Após mudar de versão do projeto, reconstrua a imagem e aplique-a aos ambientes:

```bash
dev-ctl build
dev-ctl up all
```

Isso pode recriar os containers de desenvolvimento; feche sessões antes de aplicar. Projetos e cofres persistentes são preservados.

Referências: [autenticação](https://antigravity.google/docs/install/), [migração de configurações](https://antigravity.google/docs/cli/gcli-migration/) e [referência de comandos](https://antigravity.google/docs/cli/reference).

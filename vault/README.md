# Cofre local

Esta pasta é criada automaticamente, sem credenciais prévias. Todo o conteúdo, exceto este README, é ignorado pelo Git.

- `claude/<perfil>`: configuração e autenticação Claude Code.
- `codex/<perfil>`: configuração e autenticação Codex.
- `agy/<perfil>/.gemini`: configuração e autenticação Antigravity CLI.
- `gh/<perfil>`: GitHub CLI e `.gitconfig` do perfil.
- `ssh/<perfil>`: chave dedicada e arquivos SSH desse perfil.
- `shared`: binários, pacotes, caches compartilhados (`shared/cache/{uv,pip,npm}`) e skills compartilhados.
- `_local/<ambiente>`: runtimes (`n`, `cargo`, `rustup`), pacotes e VS Code Server por ambiente.
- `_state/<ambiente>.env`: associação persistente dos perfis.
- `_history/<ambiente>`: histórico de Bash por ambiente.

O cofre inteiro é visível a todos os ambientes desta instalação. Ele organiza contas, mas não é um controle de acesso entre elas. Os arquivos são locais, protegidos pelas permissões do usuário; não ficam criptografados automaticamente. Use `vault-encrypt` para backups privados com senha e nunca publique esta pasta.

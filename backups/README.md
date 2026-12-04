# Backups e exportações

`dev-ctl backup` gera um pacote privado com credenciais. `dev-ctl vault-encrypt` gera um backup privado criptografado com age. Nenhum desses arquivos deve ir para o GitHub.

O backup privado não inclui workspaces, volumes Docker nem `vault/shared`, `vault/_local` ou `vault/_history`. Arquivos de perfis são copiados com filtros; alguns históricos e bancos `.db` podem entrar. Consulte [o conteúdo exato e a restauração](../docs/MIGRACAO-E-PUBLICACAO.md).

`dev-ctl export-kit` gera uma exportação pública do código, sem `.git`, contas, definições reais de ambientes, projetos ou backups.

Todos os arquivos desta pasta, exceto este README, são ignorados pelo Git.

# Validação da versão pública

Validação inicial realizada em **2 de dezembro de 2026**, em Linux x86_64, com Docker Engine 29.9.2 e Docker Compose 5.6.1.

## Resultados

- **33 testes automatizados passaram**, sem usar contas reais. Incluem controlador do host e execução dos scripts Bash com home/cofre temporários.
- A sintaxe dos **16 arquivos Bash** foi validada individualmente.
- O Compose aceitou o modelo gerado com caminhos contendo espaços e `$` literais.
- A exportação pública foi empacotada, extraída em outra pasta e seu setup foi executado em modo de ajuda.
- O build completo da imagem passou, baixando as imagens base e instalando os pacotes e as três CLIs de IA.
- A integração iniciou **dois ambientes temporários**, com namespaces únicos e cofres vazios. Todos os binários principais responderam a `--version`.
- Troca persistente de perfil, contexto temporário, reset do terminal, argumentos literais e identidade Git passaram no container real.
- O perfil selecionado foi preservado após recriar o container de desenvolvimento.
- Docker aninhado construiu uma imagem, executou Compose, leu bind mount e respondeu por HTTP no host.
- Recursos do daemon aninhado ficaram separados do host e do outro ambiente. Imagens persistiram após reiniciar o daemon.
- Os containers, redes e volumes criados pela integração foram removidos ao terminar.

A revisão dos arquivos distribuídos não encontrou nomes de contas/empresas da instalação de origem, seus caminhos pessoais ou assinaturas comuns de tokens/chaves privadas. O cofre, os projetos, backups e histórico Git da origem não foram usados na distribuição. O novo repositório começa na branch `main`, sem histórico importado e sem remoto pré-configurado.

Os testes adicionais cobrem a instalação automática dos comandos em um home temporário, caminhos com espaços, conflito com programas existentes, escolha de ambiente para `cli-*`, migração simulada com cópia independente, preservação da origem e recusa de sobrescrita. A migração real das contas da instalação de origem não foi executada.

## Atualização para Antigravity em 3 de dezembro de 2026

- **38 testes offline passaram**, incluindo importação privada de credenciais, recusa de sobrescrita, migração das associações antigas e seleção persistente do agy.
- A sintaxe dos 16 arquivos Bash passou novamente.
- A imagem foi construída com Antigravity CLI **1.5.23**, sem o pacote antigo Gemini CLI.
- A conta Antigravity já conectada no host foi importada explicitamente, com armazenamento em arquivo de permissão `600`, sem alterar o keyring de origem.
- Os três ambientes existentes foram recriados com a imagem nova; `agy usage --json` retornou `SUCCESS` nos três. A consulta retornou os limites da conta.
- O atualizador compartilhado `update-cli agy` executou o atualizador nativo com sucesso.
- Após uma nova recriação, o perfil permaneceu selecionado e autenticado. Shells de login resolveram `agy` na camada compartilhada e não encontraram o comando antigo `gemini`.

Esta atualização não repetiu o cenário completo de Docker aninhado descrito no registro inicial. Não houve novo login OAuth interativo nem execução de prompts nos modelos; a validação usou a credencial importada e o comando nativo de consulta de uso. O n8n-agent recebeu somente um guia; sua instalação e seu repositório de origem não foram alterados.

## Revisão documental em 4 de dezembro de 2026

Os guias foram confrontados com o controlador, o modelo Compose, o entrypoint e os scripts do container. As correções incluem seleção de ambientes, diferenças entre build e aplicação da imagem, abertura da pasta atual, uso sem TTY de `run`, persistência de perfis e conteúdo dos backups.

Uma conferência com diretórios temporários e chamadas Docker simuladas confirmou:

- `cli-status --env` respeita o ambiente indicado; `cli-update` e `dev-pkg` escolhem o executor automaticamente para as operações descritas nos guias.
- `run` não solicita terminal interativo, e `enter`/`code` resolvem a pasta atual quando ela pertence ao ambiente.
- O backup exclui `vault/shared`, `history.jsonl` e arquivos `.sqlite`, mas inclui um banco `.db` e uma skill regular dentro de um perfil.
- Os links locais dos 14 documentos existentes na revisão apontam para destinos válidos; `git diff --check` passou.

Essa revisão alterou somente documentação. Não executou atualizações de pacotes, logins, restaurações reais nem recriação de containers.

## Limites da validação inicial

Não foram realizados logins OAuth em contas reais, uso interativo das CLIs de IA, conexão gráfica do VS Code ou download das extensões pelo Marketplace. O caminho de criptografia com `age` não foi exercitado porque essa dependência opcional não estava instalada no host; o backup privado sem criptografia e sua restauração foram testados.

Outras distribuições, arquiteturas, UIDs diferentes do usuário de teste, WSL2, Docker rootless, Windows nativo e macOS não foram validados nesta execução. As dependências que seguem `latest` podem mudar; o resultado registrado corresponde às versões resolvidas neste build.

Para repetir as verificações, consulte [CONTRIBUTING.md](../CONTRIBUTING.md).

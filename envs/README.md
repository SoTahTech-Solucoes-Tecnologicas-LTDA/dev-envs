# Definições locais de ambientes

Crie ambientes com `../setup.sh` na primeira instalação ou `../bin/dev-ctl new-env NOME`.

Cada ambiente real possui `config.json` com nomes dos perfis, portas, limite de cache DinD (`docker_build_cache_limit`) e montagens. Esse arquivo é ignorado pelo Git. `compose.generated.json` é gerado pelo controlador e não deve ser editado: ele será sobrescrito.

Depois de editar portas, montagens ou `docker_build_cache_limit` no JSON, execute `dev-ctl up NOME` para aplicar. Perfis também podem estar sobrescritos por `vault/_state/<nome>.env`; use `dev-ctl switch NOME CLI PERFIL` para mudar a conta de forma coerente. `dev-ctl build` só constrói a imagem, sem aplicar mudanças aos containers.

O [template público](./_template/config.example.json) documenta o formato interno. Para automatizar uma instalação, prefira o `config.example.json` da raiz e `setup.sh --config`, que também cria os perfis e escolhe portas livres.

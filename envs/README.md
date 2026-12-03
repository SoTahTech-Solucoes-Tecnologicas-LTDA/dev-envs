# Definições locais de ambientes

Crie ambientes com `../setup.sh` na primeira instalação ou `../bin/dev-ctl new-env NOME`.

Cada ambiente real possui `config.json` com nomes dos perfis, portas e montagens. Esse arquivo é ignorado pelo Git. `compose.generated.json` é gerado pelo controlador e não deve ser editado: ele será sobrescrito.

O [template público](./_template/config.example.json) documenta o formato interno. Para automatizar uma instalação, prefira o `config.example.json` da raiz e `setup.sh --config`, que também cria os perfis e escolhe portas livres.

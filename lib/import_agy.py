"""Explicitly copy the current host Antigravity credential into a vault profile.

Run through `dev-ctl import-host agy PROFILE`. Never prints credential material.
Linux keyring access requires the optional secretstorage package and an unlocked
user session. The host keyring is read only; profiles use native file storage.
"""
import base64
import json
import os
from pathlib import Path
import sys


def main():
    destination = Path(sys.argv[1]) / 'antigravity-oauth-token'
    if destination.exists():
        raise SystemExit('Destino já tem conta agy; nada foi sobrescrito.')
    source = Path.home() / '.gemini/antigravity-cli/antigravity-oauth-token'
    raw = source.read_bytes() if source.is_file() else None
    if raw is None:
        import secretstorage
        bus = secretstorage.dbus_init()
        for collection in secretstorage.get_all_collections(bus):
            for item in collection.get_all_items():
                attrs = item.get_attributes()
                if attrs.get('service') == 'gemini' and attrs.get('username') == 'antigravity':
                    if item.is_locked():
                        raise SystemExit('Desbloqueie o keyring do usuário antes de importar.')
                    raw = item.get_secret()
                    break
            if raw is not None:
                break
    if raw is None:
        raise SystemExit('Conta agy não encontrada no host. Use dev-ctl login agy PERFIL.')
    if raw.startswith(b'go-keyring-base64:'):
        raw = base64.b64decode(raw.split(b':', 1)[1])
    data = json.loads(raw)
    if not data.get('token', {}).get('refresh_token'):
        raise SystemExit('Credencial agy não contém refresh token; use login.')
    os.umask(0o077)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with destination.open('xb') as file:
        file.write(raw)
    print('Conta agy copiada para o perfil; keyring do host preservado.')


if __name__ == '__main__':
    main()

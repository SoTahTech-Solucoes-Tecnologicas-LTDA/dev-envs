#!/usr/bin/env python3
"""Apply optional local home links, confined to the container home and vault."""
import json
import os
from pathlib import Path, PurePosixPath

vault = Path(os.environ.get('VAULT_ROOT', '/vault')).resolve()
home = Path(os.environ.get('DEV_HOME', '/home/vscode')).resolve()
config = vault / 'shared/home-links.json'
if config.exists():
    for relative, target in json.loads(config.read_text()).items():
        part = PurePosixPath(relative)
        if (part.is_absolute() or '..' in part.parts or not part.parts or not part.parts[0].startswith('.')
                or part.parts[0] in ('.claude', '.codex', '.gemini', '.ssh', '.gitconfig')
                or str(part) == '.config' or str(part).startswith('.config/gh')):
            raise SystemExit('Destino de link inválido em home-links.json')
        source = Path(target)
        if not source.is_absolute() or not source.resolve().is_relative_to(vault):
            raise SystemExit('Origem de link fora do cofre em home-links.json')
        destination = home / str(part)
        if not destination.parent.resolve().is_relative_to(home):
            raise SystemExit('Destino de link fora do home em home-links.json')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink():
            destination.unlink()
        elif destination.exists():
            backup = Path(str(destination) + '.pre-dev-envs')
            if backup.exists():
                raise SystemExit('Backup de link já existe; verifique-o antes de continuar.')
            destination.rename(backup)
        destination.symlink_to(source)

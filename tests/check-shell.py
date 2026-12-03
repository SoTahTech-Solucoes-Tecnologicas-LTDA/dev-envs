#!/usr/bin/env python3
"""Validate every Bash entry point independently, including sourced files."""
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
paths = [root / 'setup.sh', root / 'docker/entrypoint.sh']
paths += sorted((root / 'bin').glob('*'))
paths += sorted((root / 'docker/container-scripts').glob('*'))
for path in paths:
    if path.is_file():
        subprocess.run(['bash', '-n', str(path)], check=True)
print(f'PASS: syntax of {len(paths)} Bash files')

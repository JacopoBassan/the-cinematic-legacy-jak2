"""Verify Unicode path parsing with the pinned compiler, without game files."""
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from build_mod_installer import download_runtime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builder'))
import platform_tools


def main():
    platform = platform_tools.host_platform()
    game = json.loads((ROOT / 'mod-release.json').read_text(encoding='utf-8'))['game']
    pins = json.loads((ROOT / 'builder/platforms' / (platform + '.json')).read_text(encoding='utf-8'))
    archive = pins['toolArchive']
    with tempfile.TemporaryDirectory() as tmp:
        tools = Path(tmp).resolve()
        package = tools / 'tools.archive'
        download_runtime(archive['url'], archive['sha256'], package)
        if platform == 'windows-x64':
            with zipfile.ZipFile(package) as source:
                source.extractall(tools)
        else:
            with tarfile.open(package) as source:
                source.extractall(tools, filter='data')
        compiler = platform_tools.tool_path(tools, 'goalc', pins)
        path = Path('Test ⁄ Café') / 'game.gc'
        command = f'(seval (print {platform_tools.goos_path(path)}))'
        output = subprocess.check_output(
            [compiler, '--game', game, '--disable-ansi', '--cmd', command],
            cwd=tools, timeout=60)
        if path.as_posix().encode('utf-8') not in output:
            raise ValueError(f'Compiler changed the path: {output[-300:]!r}')
        print(f'{game} {platform} compiler preserved the Unicode path')


if __name__ == '__main__':
    main()

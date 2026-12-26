"""Select pinned native tools without changing the original game inputs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parent
PLATFORMS = ('windows-x64', 'macos-arm64', 'linux-x64')
RUNTIME_LIBRARIES = {
    'windows-x64': ('avcodec-63.dll', 'avformat-63.dll', 'avutil-61.dll'),
    'macos-arm64': ('libavcodec.63.dylib', 'libavformat.63.dylib', 'libavutil.61.dylib'),
    'linux-x64': ('libavcodec.so.63', 'libavformat.so.63', 'libavutil.so.61'),
}


def goos_path(path):
    """Quote a path for the GOOS reader, which accepts byte escapes, not JSON Unicode escapes."""
    data = path.as_posix().encode('utf-8')
    return '"' + ''.join(
        chr(b) if 32 <= b < 127 and b not in (34, 92) else f'\\c{b:02x}'
        for b in data
    ) + '"'


def host_platform():
    machine = platform.machine().lower()
    if sys.platform == 'win32' and machine in ('amd64', 'x86_64'):
        return 'windows-x64'
    if sys.platform == 'darwin' and machine == 'arm64':
        return 'macos-arm64'
    if sys.platform == 'linux' and machine in ('amd64', 'x86_64'):
        return 'linux-x64'
    raise ValueError('This builder supports Windows x64, Apple Silicon macOS and Linux x64')


def select(config, target=None):
    target = target or host_platform()
    if target == 'windows-x64' and config.get('platform') == target:
        return dict(config)
    if target not in ('macos-arm64', 'linux-x64') or config.get('game', 'jak2') != 'jak2':
        raise ValueError('Unsupported native game platform')
    profile = json.loads((ROOT/'platforms'/f'{target}.json').read_text())
    if profile['openGoalVersion'] != config['openGoalVersion']:
        raise ValueError('Native tools and game compatibility versions differ')
    regions = profile.pop('gameProfiles', {}).get(config.get('game', 'jak2'))
    result = {**config, **profile}
    if regions is not None:
        result['supportedSerials'] = list(regions)
        result['regionalProfiles'] = {}
        for serial, native in regions.items():
            original = config.get('regionalProfiles', {}).get(serial, {})
            result['regionalProfiles'][serial] = {
                **original, **native,
                'inputs': {**original.get('inputs', {}), **native.get('inputs', {})}}
    return result


def tool_path(tools, name, config):
    if name not in ('extractor', 'goalc', 'gk'):
        raise ValueError('Unsupported OpenGOAL tool')
    target = config.get('platform', 'windows-x64')
    if target not in PLATFORMS:
        raise ValueError('Unsupported native tool platform')
    return Path(tools)/(name+'.exe' if target == 'windows-x64' else name)


def runtime_libraries(config):
    """Validate the entire native tool set before selecting or publishing any files."""
    target = config.get('platform', 'windows-x64')
    binaries = {tool_path(Path(), name, config).name for name in ('gk', 'goalc', 'extractor')}
    supplied = set(config['tools'])
    if not config['openGoalVersion'].startswith('v0.4.') and supplied <= binaries:
        # Older self-contained runtimes have no companion libraries.
        return ()
    libraries = RUNTIME_LIBRARIES[target]
    if supplied != binaries.union(libraries):
        raise ValueError(f'Incomplete or unsupported OpenGOAL tool and library pins for {target}')
    return libraries


def executable(path, config):
    return config.get('platform', 'windows-x64') == 'windows-x64' or os.access(path, os.X_OK)


def compiler_options(config):
    return ['--instruction-set', 'arm64'] if config.get('platform') == 'macos-arm64' else []

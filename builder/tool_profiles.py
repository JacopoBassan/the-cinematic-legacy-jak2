"""Resolve one complete, reviewed tool set without changing the game profile."""
from functools import lru_cache
import hashlib
import http.client
import json
from pathlib import Path
import re

import platform_tools
from runtime_utils import sha

PRIMARY = 'v0.4.3'
PREVIOUS = 'v0.4.2'
INDEX = '/JacopoBassan/the-cinematic-legacy/main/docs/tooling/0.4.3.json'
MAX_BYTES = 65536
TRILOGY = {'files': 2916, 'sha256': '73d31caadf15ab601727e4d559b5a1accc71835bafb8a19a9bac07f652f116ab'}


def future(version):
    return isinstance(version, str) and bool(re.fullmatch(r'v0\.4\.(?:[4-9]|[1-9][0-9]{1,3})', version))


@lru_cache(maxsize=1)
def reviewed():
    """Only newer patches need the hub. Fixed HTTPS origin, no redirects or local data."""
    connection = http.client.HTTPSConnection('raw.githubusercontent.com', timeout=6)
    try:
        connection.request('GET', INDEX, headers={'Accept': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'Compatibility list returned HTTP {response.status}')
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError('Compatibility list too large')
        doc = json.loads(body)
        if (not isinstance(doc, dict) or doc.get('schemaVersion') != 1
                or doc.get('baseline') != PRIMARY or not isinstance(doc.get('profiles'), dict)
                or not all(future(v) for v in doc['profiles'])):
            raise ValueError('Invalid compatibility list')
        return doc['profiles']
    except (OSError, ValueError, http.client.HTTPException, RecursionError) as error:
        raise ValueError('Could not verify the newer tooling. Select v0.4.3 or v0.4.2 for offline setup.') from error
    finally:
        connection.close()


def fingerprint(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def for_version(base, version):
    """Only digests may vary. Never read executable names, paths or game settings from the hub."""
    if version == base['openGoalVersion']:
        return base
    if base['openGoalVersion'] != PRIMARY:
        raise ValueError('Unsupported OpenGOAL tooling baseline')
    if version == PREVIOUS:
        row = json.loads(Path(__file__).with_name('previous-tools.json').read_text())
    elif future(version):
        row = reviewed().get(version)
    else:
        row = None
    if not isinstance(row, dict) or set(row) != {'tools', 'goal_src'}:
        raise ValueError('Unreviewed OpenGOAL tooling. Select v0.4.3 or v0.4.2.')
    host = base['platform']
    tools = row['tools'].get(host) if isinstance(row['tools'], dict) else None
    tree = row['goal_src']
    if (not isinstance(tools, dict) or set(tools) != set(base['tools'])
            or not all(fingerprint(h) for h in tools.values())
            or not isinstance(tree, dict) or set(tree) != {'files', 'sha256'}
            or type(tree['files']) is not int or not 1 <= tree['files'] <= 100000
            or not fingerprint(tree['sha256'])):
        raise ValueError('Invalid reviewed OpenGOAL tool or source fingerprints')
    result = dict(base, openGoalVersion=version, tools=dict(tools),
                  sourceTrees={**base['sourceTrees'], 'goal_src': dict(tree)})
    platform_tools.runtime_libraries(result)
    return result


def check_sources(source, config):
    """Future profiles must also match every baseline GOAL file outside Jak X."""
    if not future(config['openGoalVersion']):
        return
    root = Path(source)/'goal_src'
    files = sorted((p.relative_to(root).as_posix(), p) for p in root.rglob('*')
                   if p.is_file() and p.relative_to(root).parts[0] != 'jakx')
    digest = hashlib.sha256()
    for name, path in files:
        digest.update(name.encode() + b'\0' + sha(path).encode() + b'\n')
    if {'files': len(files), 'sha256': digest.hexdigest()} != TRILOGY:
        raise ValueError('The trilogy sources changed. Use a matching installer or supported tooling.')


def choose(base, folder, official=None):
    """Identify active tooling by gk. The adapter verifies all six files before use."""
    runtime = platform_tools.tool_path(folder, 'gk', base)
    if base['openGoalVersion'] != PRIMARY:
        return base
    if runtime.is_file():
        digest = sha(runtime)
        for version in (PRIMARY, PREVIOUS):
            profile = for_version(base, version)
            if profile['tools'][runtime.name] == digest:
                return profile
        # Avoid any request for an older or damaged active install.
        if official is None or (official.is_dir() and any(future(p.name) for p in official.iterdir())):
            for version in reviewed():
                profile = for_version(base, version)
                if profile['tools'][runtime.name] == digest:
                    return profile
    # Older launchers can keep just the official release folder.
    if official is not None and not (official/PRIMARY).is_dir() and (official/PREVIOUS).is_dir():
        return for_version(base, PREVIOUS)
    return base

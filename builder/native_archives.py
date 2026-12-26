"""Verify native archives when a host and region lack a full-file digest.

The checked-in object digest covers every non-code member, including the texture
directory. Rebuild code from the pinned unmodified GOAL sources on this host.
Only the resulting compiler output is used for patching after a whole-file match.
"""
import hashlib
from pathlib import Path
import re
import shutil
import struct
import tempfile

import platform_tools

REBUILD = 'verify-native-rebuild'


def verify_static(data, source, game, name, pins):
    """Only listed native archives can use the compiler comparison path."""
    for archive, expected in pins.items():
        if name == f'out/{game}/iso/{archive}':
            manifest = source/'goal_src'/game/'dgos'/(Path(archive).stem.lower()+'.gd')
            static_inputs(data/name, manifest, expected)
            return
    raise ValueError(f'Unsupported native compile input: {name}')


def verify_unchanged(data, config):
    for name, expected in config.get('checkedNativeDigests', {}).items():
        if hashlib.sha256((data/name).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Vanilla {name} changed during conversion. Retry the build.')


def static_inputs(archive, manifest, expected):
    """Object names come from the pinned .gd, never from installed file headers."""
    entries = re.findall(r'"([^"]+\.(?:go|o))"', re.sub(r';.*', '', manifest.read_text()))
    error = f'Unsupported or modified vanilla archive: {archive.name}. Rebuild vanilla with the selected supported OpenGOAL tooling.'
    if not archive.is_file():
        raise ValueError(error)
    raw = archive.read_bytes()
    if len(raw) < 64 or struct.unpack_from('<I', raw)[0] != len(entries):
        raise ValueError(error)
    cursor = 64
    objects = {}
    for entry in entries:
        if cursor + 64 > len(raw):
            raise ValueError(error)
        size = struct.unpack_from('<I', raw, cursor)[0]
        cursor += 64
        if entry.endswith('.go'):
            if not re.fullmatch(r'[\w.+-]+\.go', entry) or entry in objects:
                raise ValueError(error)
            objects[entry] = raw[cursor:cursor + size]
        cursor += (size + 15) & ~15
    digest = hashlib.sha256()
    for name, body in sorted(objects.items()):
        digest.update(name.encode() + b'\0' + hashlib.sha256(body).hexdigest().encode() + b'\n')
    if cursor != len(raw) or digest.hexdigest() != expected:
        raise ValueError(error)
    return objects


def rebuild(data, source, tools, work, env, config, territory, pins, run):
    """Run only for explicitly selected regional profiles, before any patching."""
    game = config['game']
    iso = Path('out') / game / 'iso'
    references = {archive: data / iso / archive for archive in pins}
    selected = {archive for archive in pins if config['inputs'].get((iso/archive).as_posix()) == REBUILD}
    if not selected:
        return references
    if type(territory) is not int or territory not in (0, 1):
        raise ValueError('Missing native compiler territory')
    with tempfile.TemporaryDirectory(prefix='reference-', dir=work) as folder:
        project = Path(folder)
        shutil.copytree(source/'goal_src', project/'goal_src')
        gs = project/'goal_src'/game
        raw = project/'decompiler_out'/game/'raw_obj'
        raw.mkdir(parents=True)
        for archive, expected in pins.items():
            manifest = gs/'dgos'/(Path(archive).stem.lower()+'.gd')
            for name, body in static_inputs(references[archive], manifest, expected).items():
                (raw/name).write_bytes(body)

        # Use the verified compiled texture directory as a data input. An
        # installer need not retain the decompiler's optional texture listing.
        gp = gs/'game.gp'
        original = gp.read_text()
        anchor = """(defstep :in "$DECOMP/textures/tpage-dir.txt"
  :tool 'tpage-dir"""
        replacement = """(defstep :in "$DECOMP/raw_obj/dir-tpages.go"
  :tool 'copy"""
        if original.count(anchor) != 1:
            raise ValueError('Unexpected OpenGOAL texture directory rule')
        gp.write_text(original.replace(anchor, replacement))
        form = f'(begin (seval (set! *default-territory* {territory})) (make "$OUT/iso/GAME.CGO")'
        if game == 'jak3':
            # LPATK uses types from shared levels outside its own dependency list.
            form += ' (make-group "all-code") (make "$OUT/iso/LPATK.DGO")'
        run([platform_tools.tool_path(tools, 'goalc', config), '--game', game,
             '--proj-path', project, '--disable-ansi', *platform_tools.compiler_options(config),
             '--cmd', form + ')'], work/'00-native-reference.log', env)
        for archive in selected:
            compiled = project/iso/archive
            contents = compiled.read_bytes()
            if contents != references[archive].read_bytes():
                raise ValueError(f'Native {archive} differs from a fresh {game} build. '
                                 'Rebuild vanilla with the selected supported OpenGOAL tooling before retrying.')
            dest = work/('native-' + archive)
            compiled.rename(dest)
            references[archive] = dest
            config.setdefault('checkedNativeDigests', {})[(iso/archive).as_posix()] = hashlib.sha256(contents).hexdigest()
    return references

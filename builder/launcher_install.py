"""OpenGOAL launcher extractor adapter. Generates all game assets locally."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import tempfile
import uuid
import platform_tools
import tool_profiles
import runtime_utils as builder
import game_config as games
import install as installer

RUNTIME_FOLDERS = games.runtime_folders()


def selected_config(value=None):
    return games.validate(value) if value is not None else games.load(builder.ROOT)


def locations(mod, iso, game_config=None):
    selected = selected_config(game_config)
    game = selected['game']
    mod = Path(mod).absolute()
    installer.verify_mod_path(mod, selected)
    root = mod.parents[4]
    data = root/'active'/game/'data'
    if Path(iso).resolve() != (data/'iso_data'/game).resolve():
        raise ValueError('The launcher supplied an unexpected game directory.')
    installer.reject_reparse(data)
    return data, root/'active/bin'


def select_tools(root, config):
    """Prefer the installed pinned release, with exact hashes in either location."""
    libraries = platform_tools.runtime_libraries(config)
    candidates = (root/'versions/official'/config['openGoalVersion'], root/'active/bin')
    for folder in candidates:
        installer.reject_reparse(folder)
        if all((folder/name).is_file()
               and (name in libraries or platform_tools.executable(folder/name, config))
               and builder.sha(folder/name) == digest
               for name, digest in config['tools'].items()):
            return folder
    raise ValueError(f"Install OpenGOAL tooling {config['openGoalVersion']} through Launcher Settings > Versions. "
                     'Then install or rebuild the vanilla game using that version before retrying this mod.')


def build_source_data(data, tools):
    """Prefer the pinned tool source over the launcher's merged active copy."""
    source = tools/'data'
    installer.reject_reparse(source)
    return source if source.is_dir() else data


def runtime_sources(data, source, selected):
    folders = {name: (data if name.startswith('out/') else source)/name
               for name in selected['runtimeFolders']}
    if selected.get('platform') != 'linux-x64':
        folders['custom_assets'] = data/'custom_assets'
    return folders


def bundle_root(mod):
    """Keep long package entries readable even with Windows MAX_PATH enabled."""
    if os.name != 'nt':
        return mod
    root = os.path.abspath(mod)
    if root.startswith('\\\\?\\'):
        return Path(root)
    if root.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + root[2:])
    return Path('\\\\?\\' + root)


def read_bundle_file(root, name, reader):
    try:
        path = games.relative_file(root, name)
        installer.reject_reparse(path)
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError(f'Launcher package entry is not a regular file: {name}.')
        return reader(path)
    except FileNotFoundError as error:
        raise ValueError(f'Launcher package file missing: {name}. Re-import the complete archive.') from error
    except OSError as error:
        raise ValueError(f'Cannot read launcher package file: {name}. {error.strerror}') from error


def verify_bundle(mod, selected):
    root = bundle_root(mod)
    manifest = json.loads(read_bundle_file(root, 'bundle-manifest.json', Path.read_text))
    if manifest.get('schemaVersion') != 1 or manifest.get('gameAssetsIncluded') is not False:
        raise ValueError('Unsupported launcher bundle manifest.')
    if manifest.get('game') != selected['game']:
        raise ValueError('This launcher package belongs to a different game.')
    for name, digest in manifest['files'].items():
        if read_bundle_file(root, name, builder.sha) != digest:
            raise ValueError(f'Launcher package checksum failed: {name}. Re-import the complete archive.')
    source = '.builder/source/'
    required = {source+'launcher_install.py', source+'game-config.json', source+'game_config.py',
                source+selected['compatibilityFile'], source+selected['builderModule'].replace('.', '/')+'.py',
                platform_tools.tool_path(mod, 'extractor', selected).name}
    if not required.issubset(manifest['files']):
        raise ValueError('Launcher bundle is missing required source files.')
    return manifest


def free_space_check(mod, data, scratch, game_config=None, minimum_bytes=1024**3, *, source=None):
    selected = selected_config(game_config)
    required = max(1024**3, minimum_bytes)
    if not platform_tools.tool_path(mod, 'gk', selected).exists():
        required += sum(p.stat().st_size for folder in runtime_sources(data, source or data, selected).values()
                        for p in folder.rglob('*') if p.is_file())
        required += 128*1024**2
    if shutil.disk_usage(scratch).free < required:
        raise ValueError(f'Free at least {required/1024**3:.1f} GiB on this drive and retry installation.')


def scratch_parent(mod, config):
    override = os.environ.get('CINEMATIC_WORK_ROOT')
    if override:
        parent = Path(override)
        if not parent.is_absolute():
            raise ValueError('CINEMATIC_WORK_ROOT must be an absolute directory path.')
    elif config.get('platform') == 'linux-x64':
        # External and sandboxed launcher installs may only write inside this drive.
        parent = installer.launcher_workspace(mod)
    else:
        parent = mod.parents[4].parent/'OpenGOAL-Cinematic-Builds'
    installer.reject_reparse(parent)
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def install_generated(payload, mod, data, tools, job, game_config=None, build_module=None):
    with installer.mod_lock(mod):
        return _install_generated(payload, mod, data, tools, job, game_config, build_module)


def _install_generated(payload, mod, data, tools, job, game_config=None, build_module=None):
    selected = selected_config(game_config)
    installer.verify_mod_path(mod, selected)
    manifest = installer.verify_payload(payload) if game_config is None else installer.verify_payload(payload, selected)
    config = games.compatibility(builder.ROOT, selected)
    config = tool_profiles.for_version(config, manifest.get('openGoalVersion', config['openGoalVersion']))
    runtime_name = platform_tools.tool_path(mod, 'gk', config).name
    compiler_name = platform_tools.tool_path(mod, 'goalc', config).name
    installer.require_game_closed()
    libraries = platform_tools.runtime_libraries(config)
    names = ['data', compiler_name, *libraries, *installer.METADATA_FILES, runtime_name]
    for name in names:
        installer.reject_reparse(mod/name)
    if (mod/runtime_name).exists():
        if game_config is None:
            installer.install(payload, mod, job/'previous-release', data, tools)
        else:
            installer.install(payload, mod, job/'previous-release', data, tools,
                              game_config=selected, build_module=build_module)
        return
    installer.reject_reparse(job)
    if job.stat().st_dev != mod.stat().st_dev:
        raise ValueError('Temporary build and mod must be on the same drive for atomic installation.')
    stage = job/'installation'
    stage.mkdir()
    published = []
    originals = stage/'previous'
    rollback_failed = False
    transaction = mod/'.cinematic-transaction.json'
    transaction_data = json.dumps({'schemaVersion': 1, 'stage': str(stage),
                                   'files': names, 'token': uuid.uuid4().hex}).encode('utf-8')
    try:
        originals.mkdir()
        source = build_source_data(data, tools)
        for name, folder in runtime_sources(data, source, selected).items():
            shutil.copytree(folder, stage/'data'/name)
        for name in (runtime_name, compiler_name, *libraries):
            shutil.copy2(tools/name, stage/name)
            if name not in libraries and not platform_tools.executable(stage/name, config):
                raise ValueError(f'Staged OpenGOAL tool is not executable: {name}')
            if builder.sha(stage/name) != config['tools'][name]:
                raise ValueError(f'Staged tool or library mismatch: {name}')
        for entry in manifest['files']:
            target = stage/entry['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(payload/entry['path'], target)
        for entry in manifest['files']:
            if builder.sha(stage/entry['path']) != entry['sha256']:
                raise ValueError('Staged game asset verification failed.')
        if builder.sha(stage/runtime_name) != manifest['runtimeSha256']:
            raise ValueError('Staged runtime verification failed.')
        if game_config is None:
            installer.put_metadata(stage, mod, manifest)
        else:
            installer.put_metadata(stage, mod, manifest, selected)
        if (mod/'data').exists():
            raise ValueError('An incomplete data folder exists. Remove and re-import this mod in the launcher.')
        installer.reject_reparse(transaction)
        if transaction.exists():
            raise ValueError(f'An interrupted update requires recovery. Preserve {transaction} and {stage}.')
        installer.atomic_bytes(transaction, transaction_data)
        for name in names:
            target = mod/name
            installer.reject_reparse(target)
            # Record intent before either rename so interruption cannot strand
            # an original in the disposable stage without a rollback record.
            published.append(name)
            if target.exists():
                os.replace(target, originals/name)
            os.replace(stage/name, target)
    except BaseException as error:
        # An interruption of rollback itself must preserve every remaining
        # original, even if it lands between restoration operations.
        rollback_failed = True
        failures = []
        for name in reversed(published):
            try:
                if (originals/name).exists():
                    os.replace(originals/name, mod/name)
                elif not (stage/name).exists() and (mod/name).exists():
                    os.replace(mod/name, stage/name)
            except BaseException as restore_error:
                restore_error.add_note(f'Could not restore {mod/name}; preserve {stage}')
                failures.append(restore_error)
        if failures:
            details = '; '.join(f'{type(exc).__name__}: {exc}' for exc in [error, *failures])
            raise BaseExceptionGroup(f'Rollback incomplete; preserve {transaction} and {stage}. {details}',
                                     [error, *failures]) from None
        rollback_failed = False
        raise
    finally:
        original_error = sys.exception()
        if not rollback_failed:
            try:
                installer.reject_reparse(transaction)
                if transaction.exists():
                    if transaction.read_bytes() != transaction_data:
                        raise ValueError(f'Transaction marker changed; preserve {transaction} and {stage}')
                    transaction.unlink()
                if (stage.exists() and stage.parent == job and stage.name == 'installation'
                        and stage.resolve().is_relative_to(job.resolve())):
                    shutil.rmtree(stage)
            except BaseException as cleanup_error:
                if original_error is not None:
                    raise BaseExceptionGroup(f'Installation failed ({original_error}); cleanup also failed '
                                             f'({cleanup_error}). Preserve {stage}.',
                                             [original_error, cleanup_error]) from None
                raise


def execute(mod, iso, phase, game_config=None):
    if phase not in ('decompile', 'compile'):
        raise ValueError('Unsupported launcher installation phase.')
    selected = selected_config(game_config)
    if selected.get('platform') == 'linux-x64' and platform_tools.host_platform() != 'linux-x64':
        raise ValueError('Run the Linux installer on Linux x64')
    data, _ = locations(mod, iso, selected)
    verify_bundle(mod, selected)
    module = games.builder(selected)
    config = games.compatibility(builder.ROOT, selected)
    root = mod.parents[4]
    active = root/'active/bin'
    official = root/'versions/official'
    installer.reject_reparse(active)
    installer.reject_reparse(official)
    config = tool_profiles.choose(config, active, official)
    tools = select_tools(root, config)
    source = build_source_data(data, tools)
    if source != data:
        config = {**config, 'sourceData': str(source)}
    installer.require_game_closed()
    print(f"Checking original {selected['displayName'].split(':')[0]} installation and verified tooling {config['openGoalVersion']}", flush=True)
    # The builder independently verifies inputs at its own boundary. The first
    # launcher phase performs the early check before its compile step is offered.
    if phase == 'decompile':
        checked = module.preflight(data, tools, config, allow_texture_pack=True)
    parent = scratch_parent(mod, config)
    free_space_check(mod, data, parent, selected, config.get('minimumFreeBytes', 1024**3), source=source)
    if phase == 'decompile':
        if checked['graphicsMismatches']:
            print('The next step checks the rebuilt stock graphics and active texture pack before conversion.', flush=True)
        else:
            print('Inputs verified. Cinematic conversion runs during the next launcher step.', flush=True)
        return
    with installer.mod_lock(mod):
        job = Path(tempfile.mkdtemp(prefix=selected['game']+'-', dir=parent))
        print(f'Build logs: {job}', flush=True)
        try:
            module.build(data, tools, job/'work', job/'payload', config)
            install_generated(job/'payload', mod, data, tools, job, selected, module)
            (job/'installation.json').write_text(json.dumps({'complete':True, 'game':selected['game'], 'mod':str(mod)}, indent=2))
            for name in ('work', 'payload', 'previous-release'):
                folder = job/name
                if name == 'work' and folder.is_dir():
                    logs = job/'logs'
                    logs.mkdir()
                    for p in folder.iterdir():
                        if p.is_file() and p.suffix in ('.log', '.json'):
                            shutil.copy2(p, logs/p.name)
                if folder.exists() and folder.parent == job and folder.resolve().is_relative_to(parent.resolve()):
                    shutil.rmtree(folder)
            print('Cinematic mod installed. Use Play in OpenGOAL Launcher.', flush=True)
        except BaseException:
            print(f'Installation failed. Logs and work retained at {job}', file=sys.stderr, flush=True)
            raise


def install_signal_handlers():
    # The POSIX entry point creates a private session before starting any tools.
    # Normal SIGTERM can therefore stop its children and still run rollback.
    # SIGKILL/power loss cannot execute cleanup; the lock then refuses reuse.
    if sys.platform in ('darwin', 'linux') and os.getpgrp() == os.getpid():
        def terminate(signum, frame):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            os.killpg(os.getpgrp(), signal.SIGTERM)
            raise KeyboardInterrupt('Installation cancelled')
        signal.signal(signal.SIGTERM, terminate)


def main():
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('iso', type=Path)
    parser.add_argument('--folder', action='store_true')
    parser.add_argument('--game', required=True, choices=games.GAMES)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--decompile', action='store_true')
    group.add_argument('--compile', action='store_true')
    # The launcher calls the mod's extractor when no base ISO folder exists.
    group.add_argument('--extract', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--validate', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--extract-path', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    selected = games.load(builder.ROOT)
    if args.game != selected['game']:
        raise ValueError(f"Import this archive under OpenGOAL Launcher > {selected['game']} > Mods.")
    if args.extract or not args.folder:
        title = selected['displayName'].split(':', 1)[0]
        raise ValueError(f'Finish installing the original {title} from its game page in OpenGOAL Launcher, then retry mod setup.')
    if args.validate or args.extract_path is not None:
        parser.error('--validate and --extract-path are only valid for ISO extraction')
    mod = Path(__file__).resolve().parents[2]
    execute(mod, args.iso, 'decompile' if args.decompile else 'compile', selected)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'Cinematic installer: {error}', file=sys.stderr, flush=True)
        sys.exit(1)

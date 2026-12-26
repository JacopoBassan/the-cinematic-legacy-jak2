"""Profile switching, integrity and the bounded compatibility index. No network or disc needed."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import launcher_install as launcher
import tool_profiles as profiles
from runtime_utils import sha


def fixture(host='windows-x64'):
    selected = dict(launcher.games.default_config(), platform=host)
    return launcher.games.compatibility(launcher.builder.ROOT, selected)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        profiles.reviewed.cache_clear()
        self.addCleanup(profiles.reviewed.cache_clear)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.official = self.root/'versions/official'
        self.active = self.root/'active/bin'
        self.active.mkdir(parents=True)
        self.base = fixture()
        self.row = json.loads(Path(profiles.__file__).with_name('previous-tools.json').read_text())

    def stage(self, version):
        dest = self.official/version
        dest.mkdir(parents=True)
        result = {}
        for name in self.base['tools']:
            (dest/name).write_bytes((version + name).encode())
            result[name] = sha(dest/name)
        (self.active/'gk.exe').write_bytes((dest/'gk.exe').read_bytes())
        return result

    def test_bundled_profiles_keep_original_game_checks(self):
        with patch.object(profiles, 'reviewed', side_effect=AssertionError('unexpected network')):
            for host in profiles.platform_tools.PLATFORMS:
                base = fixture(host)
                earlier = profiles.for_version(base, 'v0.4.2')
                self.assertEqual(len(earlier['tools']), 6)
                self.assertEqual(set(base['tools']), set(earlier['tools']))
                self.assertNotEqual(base['tools'], earlier['tools'])
                for key in base:
                    if key not in ('tools', 'sourceTrees', 'openGoalVersion'):
                        self.assertEqual(base[key], earlier[key])
                self.assertNotEqual(base['sourceTrees']['goal_src'], earlier['sourceTrees']['goal_src'])
                self.assertEqual(base['openGoalVersion'], 'v0.4.3')

    def test_both_installed_choose_active_and_verify_entire_set(self):
        self.base['tools'] = self.stage('v0.4.3')
        self.row['tools']['windows-x64'] = self.stage('v0.4.2')
        with patch.object(profiles, 'reviewed', side_effect=AssertionError('unexpected network')), \
                patch.object(profiles.json, 'loads', return_value=self.row):
            for version in ('v0.4.2', 'v0.4.3'):
                folder = self.official/version
                (self.active/'gk.exe').write_bytes((folder/'gk.exe').read_bytes())
                choice = profiles.choose(self.base, self.active, self.official)
                self.assertEqual(launcher.select_tools(self.root, choice), folder)
                (folder/'avutil-61.dll').write_bytes(b'damaged')
                with self.assertRaises(ValueError):
                    launcher.select_tools(self.root, choice)

    def test_later_reviewed_patch_requires_all_six_matches(self):
        self.row['tools']['windows-x64'] = self.stage('v0.4.4')
        with patch.object(profiles, 'reviewed', return_value={'v0.4.4': self.row}):
            choice = profiles.choose(self.base, self.active, self.official)
            folder = self.official/'v0.4.4'
            self.assertEqual(launcher.select_tools(self.root, choice), folder)
            (folder/'goalc.exe').write_bytes(b'wrong compiler')
            with self.assertRaises(ValueError):
                launcher.select_tools(self.root, choice)
            with self.assertRaisesRegex(ValueError, 'trilogy sources'):
                profiles.check_sources(folder, choice)

    def test_unapproved_or_malformed_versions_cannot_supply_a_path(self):
        with patch.object(profiles, 'reviewed', return_value={}):
            for value in ('v0.4.4', 'v0.4.4-rc', 'v0.4.004', '../v0.4.3', 'v0.5.0', 'v0.4.2\n', None, 4):
                with self.assertRaises(ValueError):
                    profiles.for_version(self.base, value)

    def test_hub_cannot_change_paths_or_disable_validation(self):
        for row in (dict(self.row, inputs={}), dict(self.row, goal_src={'files': 0, 'sha256': 'x'}),
                    dict(self.row, tools={'windows-x64': {'../gk.exe': 'a'*64}}),
                    dict(self.row, tools={'windows-x64': dict(self.base['tools'], **{'gk.exe': ''})})):
            with patch.object(profiles, 'reviewed', return_value={'v0.4.4': row}), self.assertRaises(ValueError):
                profiles.for_version(self.base, 'v0.4.4')

    def test_network_failure_redirect_and_oversize_are_not_approvals(self):
        for status, body in ((302, b''), (200, b'x'*(profiles.MAX_BYTES+1)),
                             (200, b'{}'), (200, b'{"schemaVersion":1,"baseline":"v0.4.2","profiles":{}}')):
            connection = Mock()
            response = connection.getresponse.return_value
            response.status = status
            response.read.return_value = body
            with patch.object(profiles.http.client, 'HTTPSConnection', return_value=connection), \
                    self.assertRaisesRegex(ValueError, 'offline setup'):
                profiles.reviewed()
            connection.close.assert_called_once()
        with patch.object(profiles.http.client.HTTPSConnection, 'request', side_effect=OSError), \
                self.assertRaises(ValueError):
            profiles.reviewed()

    def test_official_library_checks_apply_to_future_versions(self):
        for version in ('v0.4.2', 'v0.4.3', 'v0.4.4'):
            pins = {k:v for k,v in self.base['tools'].items() if k.endswith('.exe')}
            with self.assertRaises(ValueError):
                profiles.platform_tools.runtime_libraries(dict(self.base, openGoalVersion=version, tools=pins))

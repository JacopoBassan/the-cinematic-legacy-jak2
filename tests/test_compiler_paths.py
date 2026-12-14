"""Check GOOS quoting without game assets on every CI platform.

A native install cannot cover all host filename restrictions. JSON Unicode
escapes break the reader, and quotes or backslashes can change the command.
"""
from pathlib import PurePosixPath, PureWindowsPath
import unittest

from platform_tools import goos_path


class CompilerPathTests(unittest.TestCase):
    def test_compiler_path_bytes(self):
        cases = [
            (PurePosixPath('Games⁄Mods/Jak Trilogy'), r'"Games\ce2\c81\c84Mods/Jak Trilogy"'),
            (PureWindowsPath(r'C:\Café\game.gc'), r'"C:/Caf\cc3\ca9/game.gc"'),
            (PurePosixPath('a"b\\c\r'), r'"a\c22b\c5cc\c0d"'),
            (PurePosixPath('Game Data/file.gp'), '"Game Data/file.gp"'),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(goos_path(path), expected)

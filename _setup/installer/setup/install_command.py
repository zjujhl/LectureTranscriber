"""Create transcribe.exe (run with a Python that has pip). Re-run after moving the program folder."""
import os
from pip._vendor.distlib.scripts import ScriptMaker

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
target = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "WindowsApps")
m = ScriptMaker(None, target)
m.executable = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
m.variants = {""}
m.clobber = True
m.script_template = f'''# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, {os.path.join(ROOT, "app")!r})
from %(module)s import %(import_name)s
if __name__ == "__main__":
    sys.exit(%(func)s())
'''
print(m.make("transcribe = cli:main"))

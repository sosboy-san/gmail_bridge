import os
import subprocess
import sys
import unittest
from pathlib import Path

CONTEXT = Path(__file__).resolve().parents[2] / "v2/server/context"


@unittest.skipUnless((CONTEXT / "phase3/first_setup.py").is_file(), "Packaged V2 context required")
class InstallationBootstrapTest(unittest.TestCase):
    def test_empty_in_progress_existing_and_damaged_volume(self):
        script = """
from pathlib import Path
from tempfile import TemporaryDirectory
from phase3.first_setup import write_new
from phase3.installation_bootstrap import open_product_installation
from phase3.v1_receiver import file_lock

with TemporaryDirectory() as directory:
    root = Path(directory)
    install = root / 'install'
    install.mkdir(mode=0o700)
    assert open_product_installation(install) is None
    assert not any(install.iterdir()), 'Worker must never initialize the volume'

    marker = install / 'installation-id.json'
    with file_lock(root / 'control/installation-bootstrap.lock'):
        write_new(marker, '{"schema":1,"id":"in-progress"}')
        assert open_product_installation(install) is None
    for initialize in (False, True):
        try:
            open_product_installation(install, initialize=initialize)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError('A partial installation without an owner of the lock must fail closed')
    assert marker.read_text() == '{"schema":1,"id":"in-progress"}'
    marker.unlink()

    owner = open_product_installation(install, initialize=True)
    saved = owner.snapshot()
    receiver = open_product_installation(install)
    assert receiver.snapshot() == saved
    restarted = open_product_installation(install, initialize=True)
    assert restarted.snapshot() == saved
"""
        subprocess.run([sys.executable, "-B", "-c", script], check=True,
                       cwd=CONTEXT, env={**os.environ, "PYTHONPATH": str(CONTEXT)})

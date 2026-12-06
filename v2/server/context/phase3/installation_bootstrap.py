"""Coordinate API installation initialization and worker startup."""

from contextlib import ExitStack
import errno
import os
import time

from phase3.first_setup import open_installation_volume, private
from phase3.v1_receiver import file_lock


def open_product_installation(volume, *, initialize=False, stop=None):
    """Serialize first setup with worker reads. Only the API may create state."""
    volume=private(volume,True)
    control=volume.parent/'control'
    control.mkdir(mode=0o700,exist_ok=True)
    private(control,True)
    lock=control/'installation-bootstrap.lock'
    while True:
        with ExitStack() as stack:
            try:
                stack.enter_context(file_lock(lock))
            except OSError as error:
                if not isinstance(error, BlockingIOError) and not (
                        os.name=='nt' and error.errno==errno.EACCES):
                    raise
            else:
                if not initialize and not any(volume.iterdir()):
                    return None
                return open_installation_volume(volume,local_setup_login=initialize)
        if not initialize:
            return None
        if stop is None:
            time.sleep(0.1)
        elif stop.wait(0.1):
            raise InterruptedError('Setup startup stopped')



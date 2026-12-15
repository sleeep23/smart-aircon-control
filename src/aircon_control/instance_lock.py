"""One cooperating aircon-web process per OS user, across ports/checkouts."""
from contextlib import contextmanager
from . import file_lock as fcntl
import getpass
import os
from pathlib import Path
import stat
import tempfile


def default_lock_path():
    if os.name == 'nt':
        return Path(tempfile.gettempdir()) / f'smart-aircon-control-{getpass.getuser()}.lock'
    return Path('/tmp') / f'smart-aircon-control-{os.getuid()}.lock'


@contextmanager
def single_instance(path=None):
    path = Path(path) if path is not None else default_lock_path()
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if (os.name != 'nt' and info.st_uid != os.getuid()) or not stat.S_ISREG(info.st_mode):
            raise RuntimeError('Invalid aircon-web instance lock file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('에어컨 웹 서버가 이미 실행 중입니다. 기존 서버를 종료한 뒤 다시 실행하세요. (aircon-web already running)') from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode('ascii'))
        yield
    finally:
        # Never unlink: another process may already have this inode open.
        os.close(fd)

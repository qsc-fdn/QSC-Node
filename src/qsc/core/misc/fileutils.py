# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import tempfile


def atomic_write(filename: str, data: bytes) -> None:
    """
    Write ``data`` to ``filename`` atomically.

    The data is written to a temporary file in the same directory, flushed and
    fsync'd, then ``os.replace``d over the target. A crash can therefore never
    leave a partially written file behind.

    This matters for the wallet: the persisted OTS index is the only record of
    which one-time keys have been used, so a truncated wallet that then gets
    restored from an older copy could reuse a key (which is catastrophic for
    XMSS/WOTS). The directory is fsync'd as well so the rename itself is
    durable.
    """
    directory = os.path.dirname(os.path.abspath(filename))
    os.makedirs(directory, exist_ok=True)

    # mkstemp creates the file 0600; preserve the mode of an existing target so
    # rewriting a wallet does not silently change its permissions.
    try:
        mode = os.stat(filename).st_mode & 0o777
    except OSError:
        mode = 0o600

    tmp_fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.tmp-', suffix='.wallet')
    try:
        with os.fdopen(tmp_fd, 'wb') as outfile:
            outfile.write(data)
            outfile.flush()
            os.fsync(outfile.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, filename)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    _fsync_directory(directory)


def _fsync_directory(directory: str) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)
